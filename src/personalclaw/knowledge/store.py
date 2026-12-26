"""KnowledgeStore -- SQLite backed knowledge graph with lightweight in-memory graph."""

import base64
import json
import logging
import pathlib
import re
from collections import defaultdict
from collections.abc import Sequence
from typing import Any, Callable
from uuid import uuid4

from personalclaw import memory_writes
from personalclaw.instants import backfill_zone_less, utc_now_iso
from personalclaw.knowledge import listing
from personalclaw.knowledge.library_tables import LibraryTables
from personalclaw.safety_flags import yes_or_no
from personalclaw.sqlite_compat import FTS5_REMEDY, connect_shared, probe, sqlite3

from .arrivals import fold_system_sources, repoint_moved_documents, system_source_id
from .columns import add_column
from .embedding_fingerprint import (
    FINGERPRINT_COLUMNS,
    ITEM_FRESH_PREDICATE,
    ITEM_STALE_PREDICATE,
    STALE_PREDICATE,
    EmbeddingFingerprint,
    active_fingerprint,
    count_stale_chunks,
)
from .vector_index import ChunkVectorIndex

logger = logging.getLogger(__name__)

# Query params that only track marketing/analytics — never identify the resource.
# Stripped during URL normalization so a link saved with a tracking tag dedups
# against the same link saved without it.
_TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "utm_name",
        "utm_reader",
        "fbclid",
        "gclid",
        "gclsrc",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "igshid",
        "ref",
        "ref_src",
        "ref_url",
        "yclid",
        "_hsenc",
        "_hsmi",
        "vero_id",
        "spm",
    }
)


def _external_vector_store():
    """The user's bound external chunk-vector index, or None.

    Resolved per call rather than cached on the store: a provider is enabled/disabled through
    the Store UI at runtime, and a store instance outlives that. The lookup is a dict length
    check.
    """
    from personalclaw.vector_stores.registry import active_provider

    return active_provider()


def _external_drop_item(item_id: str) -> None:
    """Drop *item_id*'s vectors from the bound external store, if any.

    Swallows every failure at WARNING for the same reason ``ChunkVectorIndex`` does: an index
    write must never fail the chunk write it shadows. The visible consequence of a swallowed
    delete is a stale extra in the external store, which the retrieval path already treats as a
    harmless extra — a candidate whose chunk row no longer joins is dropped.
    """
    provider = _external_vector_store()
    if provider is None:
        return
    try:
        provider.delete_item(item_id)
    except Exception as exc:  # noqa: BLE001 - never fail a chunk write on an index write
        logger.warning(
            "external vector store %r: delete_item(%s) failed: %s",
            getattr(provider, "name", "?"),
            item_id,
            exc,
        )


#: The column order `_external_replace_item` reads POSITIONALLY, spelled once so every
#: producer of those rows can SELECT the shape the helper contracts for (#3139). `replace_chunks`
#: holds its own INSERT tuple; the re-embed pass and the corpus backfill re-query, and a
#: hand-written shorter list there (`SELECT id, embedding`) mirrors nothing while the call site
#: still reads as correct — see `_external_replace_item`'s arity guard for why that is now loud.
_EXTERNAL_ROW_COLUMNS = (
    "id, item_id, chunk_index, text, embedding, section, line_start, line_end, "
    "embedding_model_id, embedding_provider"
)
#: How many leading columns `_external_replace_item` indexes into.
_EXTERNAL_ROW_ARITY = 8


def _external_replace_item(item_id: str, rows) -> None:
    """Replace *item_id*'s vectors in the bound external store with *rows*.

    *rows* carries `_EXTERNAL_ROW_COLUMNS` — ``(id, item_id, chunk_index, text, embedding,
    section, line_start, line_end, model_id, provider)`` — read positionally so the per-item
    route stays adjacent to the one write that produces it rather than re-querying what was
    just written.

    Delete-then-upsert, mirroring ``replace_chunks``' own delete-then-insert: a re-chunk mints
    fresh chunk ids, so upserting alone would leave every previous generation's vectors behind
    as orphans. Chunks with no embedding are skipped — an un-embedded chunk has nothing to index
    and the retrieval join excludes it anyway.

    The arity guard below is OUTSIDE the ``try`` on purpose. An unreachable store is an
    operational condition and swallows; a row of the wrong width is a PROGRAMMING error, and
    swallowing it is indistinguishable from success — it logs one WARNING nobody reads, writes
    nothing, and leaves a call site that looks right (#3139, the fourth write site's landmine).
    """
    provider = _external_vector_store()
    if provider is None:
        return
    for r in rows:
        if len(r) < _EXTERNAL_ROW_ARITY:
            raise ValueError(
                f"external vector store rows need the {_EXTERNAL_ROW_ARITY} leading columns of "
                f"({_EXTERNAL_ROW_COLUMNS}); got a {len(r)}-column row for item {item_id}"
            )
    from personalclaw.knowledge.embedder import bytes_to_floats
    from personalclaw.vector_stores.base import VectorRecord

    try:
        provider.delete_item(item_id)
        records = [
            VectorRecord(
                chunk_id=r[0],
                item_id=r[1],
                chunk_index=r[2],
                vector=bytes_to_floats(r[4]),
                section=r[5] or "",
                line_start=r[6],
                line_end=r[7],
            )
            for r in rows
            if r[4]
        ]
        provider.upsert(records)
    except Exception as exc:  # noqa: BLE001 - never fail a chunk write on an index write
        logger.warning(
            "external vector store %r: indexing %d chunk(s) of %s failed: %s",
            getattr(provider, "name", "?"),
            len(rows),
            item_id,
            exc,
        )


def _clean_tag_names(tags) -> list[str]:
    """Caller-supplied tags → the names to store: strings only, stripped, blanks and
    duplicates dropped, first-seen order kept.

    One funnel for every write path (create, update, the agent tools, the HTTP handlers)
    so no surface can put a blank or a duplicate into the tag tables. Blanks were already
    invisible before this change — ``all_tags`` has always filtered falsy names out of
    its results — so dropping them at the boundary matches observed behavior.
    """
    out: list[str] = []
    for entry in tags or []:
        if not isinstance(entry, str):
            continue
        name = entry.strip()
        if name and name not in out:
            out.append(name)
    return out


#: Alias surfaces kept per entity. Bounded for the same reason `MAX_MENTIONS_PER_ITEM` is:
#: the surfaces are fed to a trie that every ingest walks, and to the STT lexicon's phonetic
#: key set, so an entity that accumulated fifty spellings would cost every later item. Matches
#: the ceiling the memory-side alias editor already imposes (`MemoryPanel`'s ChipInput `max`).
MAX_ENTITY_ALIASES = 10


def _clean_alias_surfaces(
    aliases, *, name: str = "", existing: "list[str] | None" = None
) -> list[str]:
    """Caller-supplied alias surfaces → the surfaces to store.

    One funnel for every write path, exactly as `_clean_tag_names` is for tags: strings only,
    stripped, blanks dropped, case-insensitive duplicates collapsed (first-seen spelling
    wins), the entity's own *name* dropped because it is already the canonical surface every
    reader indexes, and the whole set capped at `MAX_ENTITY_ALIASES`.

    Deliberately does NOT apply a minimum-length or word-shape rule. `AliasIndex.add` already
    refuses a single token shorter than `MIN_ALIAS_TOKEN_LEN`, and it is the reader that knows
    which surfaces it can match — duplicating that floor here would give one rule two owners
    and let them drift. A 2-character alias is simply never indexed for mention matching while
    remaining available to `find_entity`.

    *existing* lets a second writer union into what an entity already carries without
    re-implementing the dedupe; the cap applies to the union.
    """
    out: list[str] = list(existing or [])
    seen = {s.lower() for s in out}
    skip = (name or "").strip().lower()
    if skip:
        seen.add(skip)
    if isinstance(aliases, str):  # a lone surface, not a list of characters
        aliases = [aliases]
    for entry in aliases or []:
        if isinstance(entry, (dict, list, tuple, set)):
            continue
        surface = str(entry or "").strip()
        low = surface.lower()
        if not surface or low in seen:
            continue
        seen.add(low)
        out.append(surface)
    return out[:MAX_ENTITY_ALIASES]


def _fts_tags(names: list[str]) -> str:
    """The value indexed in the FTS `tags` column: names joined by spaces.

    Recall is unaffected by the switch from the old JSON string. FTS5's default
    unicode61 tokenizer treats ``[``, ``]``, ``"`` and ``,`` as separators, so
    ``'["python", "cli"]'`` and ``'python cli'`` produce identical terms at identical
    offsets (measured, including phrase and NEAR queries).

    It does FIX one thing: ``json.dumps`` defaults to ``ensure_ascii=True``, so a tag
    like ``日本語`` was stored — and therefore indexed — as ``\\u65e5\\u672c\\u8a9e``,
    making it unsearchable. Joined names index the real characters.
    """
    return " ".join(names)


#: Marks a base64-wrapped BLOB inside an undo snapshot. `items.embedding` and
#: `chunks.embedding` are `bytes`, which `json.dumps` refuses, and a snapshot that dropped
#: them would restore an item with NO vector while reporting a complete undo.
_B64_KEY = "__b64__"


def _snapshot_value(value: Any) -> Any:
    """Make one sqlite column value JSON-safe for an undo snapshot."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {_B64_KEY: base64.b64encode(bytes(value)).decode("ascii")}
    return value


def _restore_value(value: Any) -> Any:
    """Inverse of :func:`_snapshot_value`."""
    if isinstance(value, dict) and _B64_KEY in value:
        try:
            return base64.b64decode(str(value[_B64_KEY]))
        except (ValueError, TypeError):
            return None
    return value


def _placeholders(items: Sequence[Any]) -> str:
    """``?, ?, ?`` for *items* — one placeholder per element, never interpolated values."""
    return ", ".join("?" for _ in items)


def _like_escape(text: str) -> str:
    """Escape LIKE wildcards so a title containing ``%`` or ``_`` matches literally.

    Paired with ``ESCAPE '\\'`` at the call site. Without this a title like "50% faster"
    would make the prefilter match every item in the library — which is only a performance
    bug, and a title of just "_" would make it match everything with any character there.
    """
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _sim2(value: float) -> str:
    """A similarity as two decimals, TRUNCATED rather than rounded — 0.999 must not print as
    "1.00" on a surface whose next control deletes a document. Rounding up to a flat 1.00 tells
    the user the two copies are identical, which is a stronger claim than the scorer made."""
    return f"{int(max(0.0, min(1.0, value)) * 100) / 100:.2f}"


def _dup_reason(filename_sim: float, cosine: float) -> str:
    """The per-candidate account of a near-duplicate match, as the UI renders it verbatim.

    This is UI copy that happens to live in Python, so it is written for the person deciding
    whether to delete one of two documents — not as the rule's internal name. It replaced
    ``DupVerdict.reason``, which on the positive branch is a single constant
    ("fuzzy dup (filename+cosine+date-gate)") shown identically for a 0.90 match and a 1.00 one.

    The exact-title case is the DEFINING one, not an edge case: the filename leg gates at 0.85
    Jaccard over date-stripped stems, so a surfaced candidate very often shares the anchor's
    title outright. "Title similarity 1.00" is a strange way to say that, so it says "Same title"
    and spends the words on the leg the user cannot see for themselves.
    """
    title = "Same title" if filename_sim >= 1.0 else f"Title similarity {_sim2(filename_sim)}"
    return f"{title} · content similarity {_sim2(cosine)}"


def normalize_url(url: str) -> str:
    """Canonicalize a URL for dedup: lowercase scheme+host, drop a default port and a
    bare trailing slash, sort query params and strip marketing/tracking ones, drop the
    fragment. Returns the input unchanged if it isn't parseable as http(s). So
    ``https://Example.com/`` and ``https://example.com?utm_source=x`` both canonicalize
    to ``https://example.com`` — saving either one dedups against the other."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    raw = (url or "").strip()
    if not raw:
        return raw
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return raw  # mailto:, relative, or junk — leave as-is
    host = parts.hostname or ""
    netloc = host.lower()
    if parts.port and not (
        (parts.scheme == "http" and parts.port == 80)
        or (parts.scheme == "https" and parts.port == 443)
    ):
        netloc = f"{netloc}:{parts.port}"
    if parts.username:
        cred = parts.username + (f":{parts.password}" if parts.password else "")
        netloc = f"{cred}@{netloc}"
    path = parts.path
    if path == "/":
        path = ""
    kept = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_PARAMS
    ]
    query = urlencode(sorted(kept))
    return urlunsplit((parts.scheme.lower(), netloc, path, query, ""))


class _NodeView:
    """Minimal node-attribute view supporting get, subscript, iteration, and len."""

    def __init__(self, data: dict[str, dict]):
        self._data = data

    def get(self, nid: str, default: dict | None = None) -> dict:
        return self._data.get(nid, default if default is not None else {})

    def __getitem__(self, nid: str) -> dict:
        return self._data[nid]

    def __contains__(self, nid: str) -> bool:
        return nid in self._data

    def __iter__(self):
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)


class _EdgeView:
    """Minimal edge view supporting iteration and subscript access."""

    def __init__(self, fwd: dict[str, dict[str, dict]]):
        self._fwd = fwd

    def __getitem__(self, key: tuple[str, str]) -> dict:
        u, v = key
        return self._fwd[u][v]

    def __call__(self, *, data: bool = False):  # noqa: ARG002
        for u, targets in self._fwd.items():
            for v, attrs in targets.items():
                yield u, v, attrs


class SimpleDiGraph:
    """Minimal directed graph replacing networkx.DiGraph for the subset of API we use."""

    def __init__(self) -> None:
        self._node_attrs: dict[str, dict] = {}
        self._fwd: dict[str, dict[str, dict]] = defaultdict(dict)
        self._rev: dict[str, dict[str, dict]] = defaultdict(dict)
        self.nodes = _NodeView(self._node_attrs)
        self.edges = _EdgeView(self._fwd)

    def clear(self) -> None:
        self._node_attrs.clear()
        self._fwd.clear()
        self._rev.clear()

    def add_node(self, nid: str, **attrs: object) -> None:
        self._node_attrs[nid] = attrs

    def add_edge(self, u: str, v: str, **attrs: object) -> None:
        self._fwd[u][v] = attrs
        self._rev[v][u] = attrs

    def has_edge(self, u: str, v: str) -> bool:
        return v in self._fwd.get(u, {})

    def has_node(self, nid: str) -> bool:
        return nid in self._node_attrs

    def degree(self, nid: str) -> int:
        return len(self._fwd.get(nid, {})) + len(self._rev.get(nid, {}))

    def successors(self, nid: str):
        return iter(self._fwd.get(nid, {}))

    def predecessors(self, nid: str):
        return iter(self._rev.get(nid, {}))


def knowledge_db_path(home: "pathlib.Path | None" = None, *, create: bool = True) -> pathlib.Path:
    """THE knowledge database path. One store, one path.

    `<home>/workspace/knowledge/knowledge.db` — the path the dashboard's `AppState` has always
    used. Measured live: the providers were opening `<home>/knowledge/knowledge.db` instead, so a
    workflow wrote to a second database the UI could never read. Both writes "succeeded", both
    reads "worked", and the store the user browsed simply never contained what their workflows
    persisted. A split-brain with no error on either side.

    Every knowledge reader and writer must come through here rather than composing the path
    again, because a second copy of the path is how the split-brain happened in the first place.
    ``tests/test_knowledge_contradiction.py`` enforces that as a lint over the whole package.

    ``home`` overrides the home directory for a caller that is handed one (the Doctor gets a
    ``DoctorContext.home``, which is the real home in the gateway and a tmp dir under test), and
    ``create=False`` suppresses the parent ``mkdir`` — a read-only prober must not leave a
    directory behind, since the state-inventory probe would then have an unclaimed path to
    report. Both exist so those callers can still come through here rather than recomposing.
    """
    from personalclaw.config.loader import config_dir

    root = home if home is not None else config_dir()
    path = root / "workspace" / "knowledge" / "knowledge.db"
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    return path


class KnowledgeStore(LibraryTables):
    def __init__(self, db_path: str):
        # FTS5 is ESSENTIAL here: the schema creates the `items_fts` virtual table and
        # every knowledge search (store.search_items_fts, HybridRetriever, the agent
        # knowledge tools) goes through it — there is no non-FTS fallback, so a build
        # without FTS5 cannot open a usable store. Fail AT INIT with the fixed remedy
        # rather than letting the CREATE VIRTUAL TABLE (or a later MATCH) throw a raw
        # traceback mid-query. Checked once per open; probe() is memoized.
        if not probe().fts5:
            raise RuntimeError(FTS5_REMEDY)
        self.db_path = db_path
        # The process-wide store (get_knowledge_store) is used from the event loop, from every
        # request a page makes, from the agent's tools and from the ingest and poll workers, all
        # at once — so its one connection takes every call into the driver one at a time.
        self.db = connect_shared(db_path, timeout=30, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.row_factory = sqlite3.Row
        self.graph = SimpleDiGraph()
        self._init_schema()
        self._init_embed_refusals()
        self._migrate()
        self._init_library_revision()
        # The chunk ANN index lives in THIS database file, so a chunk write and its
        # vector write travel together instead of needing a sidecar's consistency story.
        # Construction loads nothing — the sqlite-vec extension is loaded lazily on first
        # index use, so opening a store on a SQLite build that cannot load extensions costs
        # nothing and degrades to the exact scan.
        self.vec_index = ChunkVectorIndex(self.db)
        # What another home's library brought, put right where the library is opened: the
        # documents it kept, and the rows its system made. Like the schema, no session's work.
        repoint_moved_documents(self.db, pathlib.Path(self.db_path).parent / "files")
        fold_system_sources(self)
        # Knowledge is shown to every session, so from here on each statement passes the one
        # memory-write check: work that derives from an Incognito or Temporary session changes
        # nothing in it. After the schema, which no session's work writes.
        self.db.statement_check = memory_writes.check_statement
        self._load_graph()
        self.settle_embedding_verdicts()

    def _init_embed_refusals(self) -> None:
        """The table of items whose text the embedding model refused for its size, as each item
        stood (``item_updated_at``) and for that model. The derived refresh drains items with no
        vector in id order, so a refused item came first every pass and was sent again, and a
        batch's worth of them at the front held back every item behind them.
        ``reembed_all(only_missing=True)`` passes over a refused item until its text (its
        ``updated_at``) or the model changes. Its own statement, beside ``_init_schema``'s, on
        every open: ``IF NOT EXISTS`` is the migration for a library written before it."""
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS embed_refusals (
                item_id TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
                model_id TEXT,
                provider TEXT,
                item_updated_at TEXT NOT NULL,
                refused_at TEXT NOT NULL
            );
        """)

    def _init_schema(self):
        self.db.executescript("""
            -- One item = one logical document. There is no `sources` table and no
            -- `chunk_index`; chunking lives only in the embedding pipeline. Sourcing
            -- is per-item attribution (provider + url/file_path).
            CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                item_type TEXT NOT NULL,
                summary TEXT,
                embedding BLOB,
                status TEXT DEFAULT 'active',
                -- first-class typed-item fields
                gist_language TEXT,
                url TEXT, url_title TEXT, url_description TEXT,
                mime_type TEXT, file_size INTEGER, thumbnail_path TEXT,
                file_path TEXT, file_metadata TEXT DEFAULT '{}',
                word_count INTEGER DEFAULT 0,
                is_pinned INTEGER DEFAULT 0, is_archived INTEGER DEFAULT 0,
                insights TEXT DEFAULT '{}',
                ai_title TEXT,
                provider TEXT DEFAULT 'native',
                -- ingestion node-graph lifecycle
                processing_status TEXT DEFAULT '', processing_error TEXT,
                -- library curation
                read_state TEXT DEFAULT 'unread', favorited INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_items_status ON items(status);

            -- Collections. A shelf is either MANUAL (an explicit
            -- membership list) or SMART (a saved query re-run on read), which is why the
            -- query lives on the collection rather than membership rows existing for it.
            CREATE TABLE IF NOT EXISTS collections (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'manual',   -- manual | smart
                query TEXT DEFAULT '',                 -- smart only
                icon TEXT DEFAULT '',
                position INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            -- Membership. The composite PK makes add-twice a no-op rather than a
            -- duplicate row, and ON DELETE CASCADE means deleting a shelf never leaves
            -- orphan rows pointing at it.
            CREATE TABLE IF NOT EXISTS collection_items (
                collection_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                added_at TEXT NOT NULL,
                PRIMARY KEY (collection_id, item_id),
                FOREIGN KEY (collection_id) REFERENCES collections(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_collection_items_item ON collection_items(item_id);
            CREATE INDEX IF NOT EXISTS idx_collections_position ON collections(position);

            -- Tags. AUTHORITATIVE: tags live here, not in a
            -- JSON column on `items` (that column is dropped by _migrate). A surrogate
            -- integer id with `name` merely UNIQUE — rather than `name` as the PK — is
            -- what makes RENAME a single-row update instead of a cascade across every
            -- membership row and every child's parent pointer.
            CREATE TABLE IF NOT EXISTS tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                -- Adjacency-list hierarchy. NULL (not '') = a root tag: NULL is what the
                -- self-FK can express, and it keeps "no parent" out of the name space.
                -- ON DELETE SET NULL re-parents children to root rather than cascading,
                -- so deleting a parent never silently deletes the tags underneath it
                -- (the chat-folders precedent, plus the cycle guard that one lacks).
                parent_id INTEGER REFERENCES tags(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_tags_parent ON tags(parent_id);

            -- Membership. Composite PK makes tagging twice a no-op. `source` records
            -- PROVENANCE explicitly ('user' | 'ai') so the enrichment pipeline no longer
            -- has to INFER whether it may overwrite a tag by comparing the item's
            -- current tags against the previous run's topics — an ordered-list equality
            -- that rows would have broken (see pipeline/runner.py).
            CREATE TABLE IF NOT EXISTS item_tags (
                item_id TEXT NOT NULL,
                tag_id INTEGER NOT NULL,
                source TEXT NOT NULL DEFAULT 'user',
                added_at TEXT NOT NULL,
                PRIMARY KEY (item_id, tag_id),
                FOREIGN KEY (item_id) REFERENCES items(id) ON DELETE CASCADE,
                FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_item_tags_tag ON item_tags(tag_id);

            -- The FTS source is a VIEW that flattens each item's tags back into one
            -- searchable string. This is what keeps `tags` a searchable column after the
            -- JSON column is gone: an external-content FTS table's column list is fixed
            -- at creation and its `content=` target must be able to produce every column.
            -- Pointing it at `items` with a `tags` column that no longer exists makes
            -- 'rebuild' WIPE THE INDEX AND REPORT SUCCESS (measured; integrity-check
            -- afterwards still says ok), so the view is a correctness requirement, not
            -- tidiness. Ordering by name gives the flattened string a deterministic
            -- shape, which keeps the manual sync sites' delete-then-insert honest.
            CREATE VIEW IF NOT EXISTS items_fts_src AS
                SELECT i.rowid AS rowid, i.title AS title, i.content AS content,
                       (SELECT COALESCE(group_concat(t.name, ' '), '')
                          FROM item_tags it JOIN tags t ON t.id = it.tag_id
                         WHERE it.item_id = i.id
                         ORDER BY t.name) AS tags
                  FROM items i;

            CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
                title, content, tags, content=items_fts_src, content_rowid=rowid
            );

            CREATE TABLE IF NOT EXISTS entities (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                description TEXT,
                aliases TEXT DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_entities_name ON entities(name);

            CREATE TABLE IF NOT EXISTS entity_relations (
                id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL REFERENCES entities(id),
                target_id TEXT NOT NULL REFERENCES entities(id),
                relation_type TEXT NOT NULL,
                description TEXT,
                weight REAL DEFAULT 1.0,
                source_item_id TEXT REFERENCES items(id),
                created_at TEXT NOT NULL
            );

            -- Typed ITEM-level edges, sibling to the
            -- entity-level table below. Deliberately item-fields-plus-report rather than a
            -- graph database: five verbs, upserted on (source, target, relation).
            CREATE TABLE IF NOT EXISTS item_relations (
                source_item_id TEXT NOT NULL REFERENCES items(id),
                target_item_id TEXT NOT NULL REFERENCES items(id),
                relation_type TEXT NOT NULL,
                confidence REAL DEFAULT 1.0,
                provenance TEXT DEFAULT 'extracted',
                created_at TEXT NOT NULL,
                PRIMARY KEY (source_item_id, target_item_id, relation_type)
            );

            CREATE INDEX IF NOT EXISTS idx_item_relations_source
                ON item_relations(source_item_id);
            CREATE INDEX IF NOT EXISTS idx_item_relations_target
                ON item_relations(target_item_id);

            -- Per-MARKER attribution for a synthesized item. Sibling to
            -- item_relations, and deliberately NOT the same thing: a relation says two items
            -- are connected, a citation says WHICH numbered source supports which sentence.
            -- The synthesis path used to store the whole retrieved set as its "citations",
            -- which answers "what did we look at" and cannot answer the question a reader
            -- challenging a claim asks. Keyed on (item_id, marker) because the marker number
            -- the prompt displayed is the identity -- one source cited in three sentences is
            -- one row, and a re-synthesis reusing marker 2 for a different source overwrites
            -- rather than accumulating two answers for [2].
            --
            -- No REFERENCES items(id) on source_item_id on purpose: a source deleted after
            -- the synthesis was written should leave the attribution readable ("this claim
            -- cited an item that is gone") rather than have foreign_keys=ON refuse the
            -- delete or cascade the evidence away.
            CREATE TABLE IF NOT EXISTS item_citations (
                item_id TEXT NOT NULL,
                marker INTEGER NOT NULL,
                source_item_id TEXT NOT NULL,
                chunk_index INTEGER NOT NULL DEFAULT -1,
                excerpt TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (item_id, marker)
            );

            -- "What else cites this item" -- the reverse lookup, which has no covering index
            -- from the primary key.
            CREATE INDEX IF NOT EXISTS idx_item_citations_source
                ON item_citations(source_item_id);

            CREATE INDEX IF NOT EXISTS idx_entity_relations_source_id
                ON entity_relations(source_id);
            CREATE INDEX IF NOT EXISTS idx_entity_relations_target_id
                ON entity_relations(target_id);

            CREATE TABLE IF NOT EXISTS mentions (
                item_id TEXT NOT NULL REFERENCES items(id),
                entity_id TEXT NOT NULL REFERENCES entities(id),
                context TEXT,
                created_at TEXT NOT NULL,
                PRIMARY KEY (item_id, entity_id)
            );

            -- "The entity linker has LOOKED at this item". One row per
            -- item, written by `link_backfill` after it runs the deterministic alias
            -- linker over the item's text — whether or not that found anything.
            --
            -- 🔴 This exists because `mentions` cannot express it. `mentions` records
            -- what was FOUND, and an item that names no known entity legitimately has
            -- zero rows there — indistinguishable from an item nobody has swept. A
            -- backfill keyed on "has no mentions" would therefore re-link the same
            -- unlinkable items on every maintenance tick and never advance to the rest of
            -- the library. Separating "looked" from "found" is what makes the sweep
            -- terminate.
            --
            -- Resume state is still the ROWS, never a cursor: each item's sweep row
            -- commits with its own mentions, so a killed run resumes by asking the
            -- backlog query again and no crash window can strand a cursor that disagrees
            -- with the data.
            CREATE TABLE IF NOT EXISTS mention_sweeps (
                item_id TEXT PRIMARY KEY REFERENCES items(id),
                swept_at TEXT NOT NULL
            );

            -- Reading annotations get their own table rather than reusing `mentions`:
            -- `mentions` is (item_id, entity_id) keyed, so
            -- storing a highlight there would require MINTING AN ENTITY per highlighted
            -- sentence, which would put reading debris into the entity graph, the
            -- `/entities` surfaces and orphan-pruning. A highlight is also not an
            -- entity↔item edge: it needs a re-anchoring locator (`quote` + which
            -- `occurrence` of it) that `mentions.context` cannot express.
            --
            -- Anchoring is by TEXT, not character offset: the reader renders markdown, so
            -- offsets into the raw source do not survive the transform. `occurrence` is
            -- the 0-based index of this quote among identical strings in the rendered
            -- article, which is what makes two highlights of the same repeated sentence
            -- distinct rows. An edited body may orphan an anchor — the row survives and
            -- still lists, it just stops re-marking, which is the honest failure.
            -- ON DELETE CASCADE: deleting the item takes its highlights with it.
            CREATE TABLE IF NOT EXISTS annotations (
                id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                quote TEXT NOT NULL,
                occurrence INTEGER NOT NULL DEFAULT 0,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_annotations_item ON annotations(item_id);

            -- Extracted-content pool (knowledge node-graph engine). Each row is
            -- one node's output for an item — the drillable per-item bundle the
            -- ingestion DAG produces (transcript, video-text, pdf-table, …). Many
            -- rows per item; insights + chunk/embed read the whole bundle.
            CREATE TABLE IF NOT EXISTS extracted_contents (
                id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                node_type TEXT NOT NULL,
                backend TEXT DEFAULT '',
                text TEXT DEFAULT '',
                metadata TEXT DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_extracted_item_id ON extracted_contents(item_id);

            -- Chunk index. ADDITIVE to the item's whole-item embedding: the item
            -- row keeps its own vector, and each chunk carries a vector over a
            -- structural slice of the document so retrieval can reach content deep in a
            -- long doc and cite it to a section/line span. `chunk_index` is the 0..N-1
            -- order within the item (a chunker detail, distinct from the retired legacy
            -- source/chunk model). ON DELETE CASCADE means a deleted item drops its
            -- chunks with it.
            -- `embedding_model_id`/`embedding_provider` fingerprint the vector:
            -- the dimension partition in `vector_index` cannot tell two DIFFERENT 384-dim
            -- models apart, so without these a model swap leaves old vectors being scored
            -- against the new model's queries. NULL means "provenance unknown" and reads
            -- as stale. See `knowledge/embedding_fingerprint.py`.
            CREATE TABLE IF NOT EXISTS chunks (
                id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                chunk_index INTEGER NOT NULL,
                text TEXT NOT NULL,
                embedding BLOB,
                section TEXT,
                line_start INTEGER,
                line_end INTEGER,
                embedding_model_id TEXT,
                embedding_provider TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_chunks_item_id ON chunks(item_id);

            -- Item-similarity edges. The store had no similarity-derived edge of
            -- any kind: the chunk vector index was queried at READ time and never
            -- materialised into a graph, so "related items" could only be answered by an
            -- unthresholded shared-entity COUNT. This table is that graph.
            --
            -- One row per unordered ITEM PAIR, stored in canonical (min, max) id order so
            -- the pair has exactly one representation and `UNIQUE` can enforce it. Without
            -- canonicalisation A→B and B→A are two rows the uniqueness constraint cannot
            -- see, and every reader would have to union both legs and de-duplicate.
            --
            -- ON DELETE CASCADE on BOTH legs, so deleting either endpoint removes the edge
            -- with no application code involved. That is real here and not decoration:
            -- `PRAGMA foreign_keys=ON` is set on this connection at open (see `__init__`),
            -- which is the only thing that makes a SQLite FK action fire at all.
            --
            -- `source_chunk_index` / `target_chunk_index` are PROVENANCE: the pair of
            -- chunks whose cosine won the MAX roll-up. An edge can therefore explain
            -- itself — "these two documents are related because §3 of one and §7 of the
            -- other say the same thing" — instead of asserting a bare number. They are
            -- nullable because a pass may legitimately be unable to name the winner (a
            -- chunk row deleted between scoring and write).
            --
            -- `by_source` / `by_target` are the WRITER CLAIMS, and they are what makes
            -- recomputing one item non-destructive. A canonical edge (X, Y) has exactly
            -- two possible authors — X's pass and Y's pass — so two flags capture the
            -- whole claim set in bounded space. Recomputing X clears only X's flag on the
            -- pairs X no longer derives and deletes the row only once BOTH flags are
            -- clear. A plain `DELETE WHERE source_item_id = X` cannot do this: when
            -- X < Y the canonical source of an edge that Y's pass discovered is X, so
            -- that delete silently destroys Y's finding, and the naive both-legs delete
            -- destroys every neighbour's finding.
            CREATE TABLE IF NOT EXISTS item_similarity_edges (
                source_item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                target_item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                score REAL NOT NULL,
                source_chunk_index INTEGER,
                target_chunk_index INTEGER,
                by_source INTEGER NOT NULL DEFAULT 0,
                by_target INTEGER NOT NULL DEFAULT 0,
                computed_at TEXT NOT NULL,
                UNIQUE(source_item_id, target_item_id)
            );

            -- The source leg is already covered by the UNIQUE index's leading column;
            -- the target leg needs its own so a neighbour lookup and the GLOBAL degree
            -- cap (which counts inbound edges too) are not table scans.
            CREATE INDEX IF NOT EXISTS idx_item_sim_edges_target
                ON item_similarity_edges(target_item_id);

            -- The similarity sweep marker, keyed the same way the linker's
            -- `mention_sweeps` is and for the identical reason: the backlog must be keyed
            -- on whether the pass LOOKED at an item, never on whether it produced an
            -- edge. An item can legitimately have no neighbour above the cosine floor, so
            -- a backlog keyed on "has no edges" never gains a row, never drains, and —
            -- because the maintenance host re-invokes a batched pass until it returns 0 —
            -- lets the head of the backlog absorb every sub-batch forever.
            --
            -- ON DELETE CASCADE (which `mention_sweeps` predates) so a deleted item's
            -- marker goes with it rather than accumulating for the life of the library.
            CREATE TABLE IF NOT EXISTS similarity_sweeps (
                item_id TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
                swept_at TEXT NOT NULL
            );

            -- The markdown-projection ledger. One row per item that has a file in
            -- the knowledge vault, carrying everything the two-way sync needs to tell four
            -- states apart without asking the file system twice: which file it is, which
            -- `items.updated_at` it was rendered from, and the `body_hash` of the bytes we
            -- last wrote. Diffing those two against reality gives (a) unchanged, (b) the
            -- store moved, (c) the OWNER edited the file, (d) BOTH moved — and only (d) is
            -- a conflict. Without the stored hash, (c) and (d) are indistinguishable and
            -- every projection resolves silently toward the database.
            --
            -- 🔴 DELIBERATELY NO FOREIGN KEY, unlike `similarity_sweeps` right above. The
            -- row's second job is to be the only record that a file EXISTS: `ON DELETE
            -- CASCADE` would take the row away with the item and strand its file forever,
            -- which is precisely the "a removed item leaves no orphan file" clause. So the
            -- row outlives the item on purpose and `orphan_vault_projections()` is what
            -- collects it — a deliberate soft reference, the same call `intent_outcomes`
            -- makes and for a related reason.
            --
            -- `owner_deleted` is the OTHER direction, and it is a tombstone rather than an
            -- absence: a file the owner deleted must not be re-created on the next pass, and
            -- "no row" would mean exactly "project it again". A tombstone keeps the deletion
            -- explicit and reversible (clear the flag, the page comes back) instead of
            -- silently losing an argument with the projector every fifteen minutes.
            -- `seen_mtime` is the ONLY reason the absorb half is affordable: it lets a pass
            -- decide "did the owner touch this file?" from one `stat` instead of a read, and
            -- it is updated on every EXAMINATION rather than only on a write. Keyed the other
            -- way — "is the file newer than the projection?" — a page we looked at and
            -- refused (a conflict, an unparseable edit) would stay a candidate forever, and
            -- because the maintenance host re-invokes a batched pass until it returns 0, one
            -- unresolved page would burn every sub-batch of every tick.
            CREATE TABLE IF NOT EXISTS vault_projections (
                item_id TEXT PRIMARY KEY,
                relpath TEXT NOT NULL,
                projected_updated_at TEXT NOT NULL DEFAULT '',
                projected_body_hash TEXT NOT NULL DEFAULT '',
                projected_at TEXT NOT NULL DEFAULT '',
                owner_deleted INTEGER NOT NULL DEFAULT 0,
                seen_mtime REAL NOT NULL DEFAULT 0,
                conflict TEXT NOT NULL DEFAULT ''
            );

            -- Intent outcomes (Tier-3, redesign). A natural-language intent's match
            -- against one item, stored BY VALUE: the takeaway + typed fields + a
            -- denormalized item title are copied in. item_id is a SOFT back-reference
            -- (nullable, no cascade) — deleting the item or disconnecting a provider
            -- nulls the ref but never loses the gathered insight.
            CREATE TABLE IF NOT EXISTS intent_outcomes (
                id TEXT PRIMARY KEY,
                intent_id TEXT NOT NULL,
                intent_name TEXT DEFAULT '',
                item_id TEXT,
                item_title TEXT DEFAULT '',
                takeaway TEXT DEFAULT '',
                fields TEXT DEFAULT '[]',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_intent_outcomes_intent ON intent_outcomes(intent_id);
            CREATE INDEX IF NOT EXISTS idx_intent_outcomes_item ON intent_outcomes(item_id);

            -- Undo snapshots for the structural editing verbs. One row per applied
            -- restructure, holding the COMPLETE prior state of every item the verb touched:
            -- the item rows, their tags, collection memberships, mentions, annotations,
            -- item-level relations and citations. `undo` replays it.
            --
            -- 🔴 The snapshot lives in THIS database and NOT in process memory, and that is
            -- the load-bearing choice. An in-memory undo is lost by the one event most likely
            -- to follow a restructure the user regrets — a gateway restart (backend changes
            -- never hot-reload, so a dev restart strands it too) — and "reversible within the
            -- session" would then mean "reversible until something restarts", which is not a
            -- promise a user can risk a destructive restructure against. Living in the same
            -- file as the rows it describes also means the snapshot and the data commit or
            -- roll back TOGETHER; a sidecar could disagree with the store after a crash
            -- between the two writes, and a WRONG undo is worse than no undo.
            --
            -- Deliberately NO `REFERENCES items(id)`: the snapshot's whole job is to outlive
            -- the deletion of the items it describes (a merge deletes one). With
            -- `foreign_keys=ON` an FK here would either refuse the merge or cascade the undo
            -- away at exactly the moment it becomes the only copy of the prior state.
            CREATE TABLE IF NOT EXISTS restructure_undo (
                token TEXT PRIMARY KEY,
                verb TEXT NOT NULL,
                item_id TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                snapshot TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_restructure_undo_created
                ON restructure_undo(created_at);

        """)
        self.db.commit()

    # First-class typed-item columns. Each
    # is nullable/defaulted so older DBs migrate transparently. ``item_type`` stays
    # the storage column; the API exposes it as ``type`` (the 12-value enum).
    _NEW_ITEM_COLUMNS = (
        ("gist_language", "TEXT"),
        ("url", "TEXT"),
        ("url_title", "TEXT"),
        ("url_description", "TEXT"),
        ("mime_type", "TEXT"),
        ("file_size", "INTEGER"),
        ("thumbnail_path", "TEXT"),
        ("file_path", "TEXT"),
        ("file_metadata", "TEXT DEFAULT '{}'"),
        # The typed taxonomy, distinct from `item_type` (which
        # routes the ingestion graph). Nullable so every existing row stays valid.
        ("kind", "TEXT"),
        # The derived logical identity `{kind}:{normalized_title}` (semantics.logical_key).
        # Indexed, because lookup-before-write happens on every persist and a table scan
        # there would make idempotency cost more than the duplicate it prevents.
        ("logical_key", "TEXT"),
        # A hash of what was persisted, so a retried/rewound write is a no-op rather than
        # a second copy.
        ("content_hash", "TEXT"),
        # Separate from `updated_at`: an item re-CHECKED yesterday is fresh even if it was
        # written a year ago, and collapsing the two loses exactly that distinction.
        ("last_verified", "TEXT"),
        # Optional absolute expiry for knowledge that goes stale on a known clock.
        ("expires_at", "TEXT"),
        ("word_count", "INTEGER DEFAULT 0"),
        ("is_pinned", "INTEGER DEFAULT 0"),
        ("is_archived", "INTEGER DEFAULT 0"),
        ("insights", "TEXT DEFAULT '{}'"),
        ("ai_title", "TEXT"),
        # Who set `title`: 'user' once a person has typed or kept one (the create form, an
        # edit, taking the suggested title). Enrichment never replaces a title a person set;
        # NULL is a placeholder the item was created with (a file name, a content prefix).
        # Recorded rather than inferred from the value: a kept file name EQUALS the file
        # name, so "still titled by its file name" could not tell hers from the placeholder.
        ("title_source", "TEXT"),
        ("provider", "TEXT DEFAULT 'native'"),
        # Ingestion node-graph lifecycle: queued|processing|done|failed|partial.
        ("processing_status", "TEXT DEFAULT ''"),
        ("processing_error", "TEXT"),
        # Library curation. Read state is a THREE-value cycle,
        # not a boolean: "reading" is the state a reading list exists to represent, and
        # collapsing it into unread/read is what makes such lists useless.
        ("read_state", "TEXT DEFAULT 'unread'"),
        ("favorited", "INTEGER DEFAULT 0"),
        # The model that wrote `embedding` — the fingerprint `chunks` carries — so the
        # re-index re-embeds only the items the model bound now has not embedded. NULL on a
        # vector written before it was recorded: unknown provenance reads as stale, as it does
        # for a chunk.
        *FINGERPRINT_COLUMNS,
    )

    def _migrate(self):
        """Add columns missing in older DBs, and drop the legacy source/chunk model
        (one item = one logical doc; sourcing is per-item attribution)."""
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(items)").fetchall()}
        # Drop the legacy `namespace` column: it only ever held 'default' and drove just
        # optional filtering — never the cwd/workspace partitioning it was meant for. The
        # index goes too. (SQLite ≥3.35 supports DROP COLUMN; ignore on older engines —
        # a dormant column is harmless, the code no longer references it.)
        if "namespace" in cols:
            self.db.execute("DROP INDEX IF EXISTS idx_items_namespace")
            try:
                self.db.execute("ALTER TABLE items DROP COLUMN namespace")
            except sqlite3.OperationalError:
                pass
        for col, decl in self._NEW_ITEM_COLUMNS:
            if col not in cols:
                add_column(self.db, "items", f"{col} {decl}")
        # The logical-key index is created HERE rather than in the schema block, because
        # that block runs before `_migrate` adds the column — a CREATE INDEX there fails on a
        # fresh db and silently no-ops on an upgraded one. Creating it after the ALTERs is the
        # only ordering that works for both. Lookup-before-write runs on every persist, so
        # without this the plan is a full SCAN (measured, not assumed).
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_items_logical_key ON items(logical_key)")
        # Clean break: drop the legacy chunk/source model from existing DBs. A
        # previously-chunked doc collapses to its first row (chunk_index 0); the
        # extra chunk rows + their mentions/relations are removed. Legacy tables are
        # dropped first so deleting chunk-item rows can't trip a stale FK. FK
        # enforcement is suspended for the structural rewrite (toggle outside any txn).
        #
        # Keyed on `chunk_index` ALONE — not `source_id` — because the watched sources
        # reclaim `items.source_id` (and the `sources` table name) with new meaning: a
        # WatchedSource item's origin identity. The legacy chunk model ALWAYS carried
        # `chunk_index`, so it is the reliable marker; keying on `source_id` too would
        # make this block drop the column (added below in `_migrate_sources`) on
        # every reopen. The schema is created AFTER this block for the same reason.
        if "chunk_index" in cols:
            self.db.execute("PRAGMA foreign_keys=OFF")
            with self.db.held():
                self.db.execute("BEGIN")
                try:
                    self.db.execute("DROP TABLE IF EXISTS source_locations")
                    self.db.execute("DROP TABLE IF EXISTS ingestion_jobs")
                    self.db.execute("DROP TABLE IF EXISTS sources")
                    # Drop dependents of the chunk rows we're about to remove.
                    chunk_items = "SELECT id FROM items WHERE COALESCE(chunk_index, 0) <> 0"
                    self.db.execute(
                        f"DELETE FROM mentions WHERE item_id IN ({chunk_items})"
                    )  # noqa: S608
                    self.db.execute(
                        f"DELETE FROM entity_relations WHERE source_item_id IN ({chunk_items})"
                    )  # noqa: S608
                    self.db.execute(
                        f"DELETE FROM extracted_contents WHERE item_id IN ({chunk_items})"
                    )  # noqa: S608
                    self.db.execute("DELETE FROM items WHERE COALESCE(chunk_index, 0) <> 0")
                    self.db.execute("DROP INDEX IF EXISTS idx_items_source_id")
                    for col in ("source_id", "chunk_index"):
                        if col in cols:
                            self.db.execute(f"ALTER TABLE items DROP COLUMN {col}")
                    self.db.execute("COMMIT")
                except Exception:
                    self.db.execute("ROLLBACK")
                    raise
                finally:
                    self.db.execute("PRAGMA foreign_keys=ON")
        if "tags" in cols:
            self._migrate_tags_to_rows()
        # Add the source store LAST, after the legacy chunk
        # block above has dropped the old `sources` table + `source_id` column. Ordering
        # is load-bearing: the legacy DROP keys on `chunk_index` (not `source_id`) so it
        # can't clobber these, and creating the schema here (not in `_init_schema`)
        # means a `DROP TABLE sources` on an upgrading DB is always followed by the fresh
        # CREATE rather than racing it.
        self._migrate_sources()
        self._migrate_chunk_fingerprint()
        self._migrate_phase_outcomes()
        # Prune orphan entities (no mentions/relations) + stale relations.
        with self.db.held():
            self.db.execute("BEGIN")
            try:
                self.db.execute(
                    "DELETE FROM entity_relations WHERE source_id NOT IN (SELECT id FROM entities) OR target_id NOT IN (SELECT id FROM entities)"  # noqa: E501
                )
                self._drop_orphan_entities()
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        # A stamp written before the store recorded offsets is this machine's local time with
        # none; rewritten as its UTC instant, so it sorts and compares with every newer one.
        backfill_zone_less(self.db)

    def _migrate_chunk_fingerprint(self) -> None:
        """Add the embedding fingerprint columns to a ``chunks`` table without them.

        Deliberately leaves the existing rows NULL rather than back-stamping them with the
        currently-active model: nothing in a database written before this column knows which
        model produced those vectors, and inventing the answer is precisely the silent
        same-dimension comparison the fingerprint removes. A NULL fingerprint reads as stale, so
        an upgraded library reports its chunk layer as needing a re-index — which is the
        true statement — instead of quietly scoring unknown vectors.
        """
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(chunks)").fetchall()}
        for col, decl in FINGERPRINT_COLUMNS:
            if col not in cols:
                add_column(self.db, "chunks", f"{col} {decl}")

    #: The catch-all line an ingest wrote on an item whose steps were only skipped, before each
    #: step recorded its own outcome. Matched to its end: it was always the last clause.
    _LEGACY_SKIP_LINE = re.compile(r"(?:;\s*|\s+)?Skipped \(optional steps unavailable\):.*$", re.S)

    def _migrate_phase_outcomes(self) -> None:
        """Rewrite every item's step map from bare status words to outcomes, once.

        An item processed before each step recorded its outcome (status, reason, fix) holds
        ``node_phases`` as ``{"ocr": "skipped"}`` and, when steps were skipped, a catch-all
        ``"Skipped (optional steps unavailable): …"`` clause on its status line. Every reader now
        reads ``node_phases[<step>]["status"]``, so each word becomes an outcome
        (``pipeline.outcomes.legacy``), and the catch-all clause is removed: the steps carry it
        now. Idempotent — the query finds nothing once every map holds outcomes and no line
        carries the clause — and one transaction, so a crash leaves either state, never half.
        """
        from personalclaw.knowledge.pipeline.outcomes import legacy

        rows = self.db.execute(
            "SELECT id, file_metadata, processing_error FROM items WHERE "
            "(json_valid(file_metadata) AND EXISTS (SELECT 1 FROM "
            "json_each(file_metadata, '$.node_phases') WHERE type = 'text')) "
            "OR processing_error LIKE '%Skipped (optional steps unavailable):%'"
        ).fetchall()
        if not rows:
            return
        with self.db.held():
            self.db.execute("BEGIN")
            try:
                for row in rows:
                    try:
                        meta = json.loads(row["file_metadata"] or "{}")
                    except (TypeError, ValueError):
                        meta = None
                    phases = meta.get("node_phases") if isinstance(meta, dict) else None
                    if isinstance(phases, dict):
                        meta["node_phases"] = {
                            step: legacy(value) if isinstance(value, str) else value
                            for step, value in phases.items()
                        }
                    error = self._LEGACY_SKIP_LINE.sub("", row["processing_error"] or "").strip()
                    self.db.execute(
                        "UPDATE items SET file_metadata = ?, processing_error = ? WHERE id = ?",
                        (
                            json.dumps(meta) if isinstance(meta, dict) else row["file_metadata"],
                            error or None,
                            row["id"],
                        ),
                    )
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise

    def _migrate_tags_to_rows(self):
        """Move tags from the legacy `items.tags` JSON column into `tags`/`item_tags`,
        then DROP the column. Clean break: one pass, no dual-path.

        Guarded by the caller on ``"tags" in cols``, which is the whole idempotence
        mechanism — knowledge.db has no schema version to gate on, matching how
        ``_init_schema`` relies on ``IF NOT EXISTS``.

        Three deliberate choices, each guarding a way this could silently lose data:

        1. **A per-row Python parse, not SQL ``json_each``.** ``json_each`` RAISES on a
           malformed value, and malformed values genuinely exist: ``_serialize_item`` has
           always swallowed ``JSONDecodeError``, so the store has tolerated them for the
           column's whole life. SQL would abort the migration (or, wrapped in a bare
           except, drop that item's tags). Parsing here means one bad row costs one
           warning, not everyone's tags.
        2. **Count reconciliation before COMMIT.** Every distinct tag name found must
           exist as a row afterwards; a mismatch rolls back. Once the column is dropped
           the source data is GONE — there is no second attempt, and the pre-1.0 banner
           means no migration safety net either.
        3. **The FTS table is dropped and recreated, never rebuilt.** Its column list is
           fixed at creation and its ``content=`` target changes here (``items`` → the
           ``items_fts_src`` view). Calling ``'rebuild'`` while it still points at the
           dropped column WIPES THE INDEX AND REPORTS SUCCESS — measured, with
           ``integrity-check`` still reporting ok afterwards.
        """
        rows = self.db.execute("SELECT id, tags FROM items").fetchall()
        # item id -> ordered, de-duplicated tag names. Insertion order is preserved
        # because the AI-vs-user provenance backfill below reads it, and because
        # `_serialize_item` used to return tags in exactly this order.
        per_item: dict[str, list[str]] = {}
        found: set[str] = set()
        salvaged = 0
        for row in rows:
            raw = row["tags"]
            if not raw:
                continue
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                # Not valid JSON. The column has held such values for as long as it has
                # existed (the reader swallowed the error), so salvage rather than lose:
                # treat a bare/comma-separated string as tag names.
                parsed = [p for p in str(raw).strip("[]").replace('"', "").split(",")]
                salvaged += 1
            if not isinstance(parsed, list):
                parsed = [parsed]
            names: list[str] = []
            for entry in parsed:
                if not isinstance(entry, str):
                    continue
                name = entry.strip()
                # Empty strings are dropped, matching `all_tags`, which has always
                # filtered falsy names out of its results.
                if name and name not in names:
                    names.append(name)
            if names:
                per_item[row["id"]] = names
                found.update(names)

        now = utc_now_iso()
        self.db.execute("PRAGMA foreign_keys=OFF")
        with self.db.held():
            self.db.execute("BEGIN")
            try:
                for name in sorted(found):
                    self.db.execute(
                        "INSERT OR IGNORE INTO tags (name, created_at) VALUES (?, ?)",
                        (name, now),
                    )
                ids = {
                    r["name"]: r["id"]
                    for r in self.db.execute("SELECT id, name FROM tags").fetchall()
                }
                for item_id, names in per_item.items():
                    for name in names:
                        self.db.execute(
                            "INSERT OR IGNORE INTO item_tags (item_id, tag_id, source, added_at) "
                            "VALUES (?, ?, ?, ?)",
                            (item_id, ids[name], self._migrated_tag_source(item_id, names), now),
                        )

                # Reconcile BEFORE the irreversible step.
                landed = {
                    r["name"]
                    for r in self.db.execute(
                        "SELECT DISTINCT t.name FROM tags t JOIN item_tags it ON it.tag_id = t.id"
                    ).fetchall()
                }
                if landed != found:
                    missing = sorted(found - landed)
                    raise RuntimeError(
                        f"tag migration would lose {len(missing)} tag(s): {missing[:10]} — "
                        "rolling back, the JSON column is untouched"
                    )

                self.db.execute("ALTER TABLE items DROP COLUMN tags")
                # Recreate the FTS table against the new view (see the docstring — never
                # 'rebuild' here), then repopulate from the view itself.
                self.db.execute("DROP TABLE IF EXISTS items_fts")
                self.db.execute(
                    "CREATE VIRTUAL TABLE items_fts USING fts5("
                    "title, content, tags, content=items_fts_src, content_rowid=rowid)"
                )
                self.db.execute(
                    "INSERT INTO items_fts (rowid, title, content, tags) "
                    "SELECT rowid, title, content, tags FROM items_fts_src"
                )
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
            finally:
                self.db.execute("PRAGMA foreign_keys=ON")

        if salvaged:
            logger.warning(
                "tag migration: salvaged tags from %d item(s) whose tags column held "
                "invalid JSON",
                salvaged,
            )
        logger.info(
            "tag migration: %d distinct tag(s) across %d item(s) moved to rows",
            len(found),
            len(per_item),
        )

    def _migrated_tag_source(self, item_id: str, names: list[str]) -> str:
        """Provenance for a tag being backfilled: 'ai' only when the item's stored
        insights say the AI produced exactly this tag set.

        Getting this right at migration time is what lets the enrichment pipeline stop
        INFERRING provenance. Ties break toward ``'user'``: mislabelling a user's tag as
        AI-authored makes it eligible to be overwritten on the next enrichment, which is
        silent data loss, while mislabelling an AI tag as the user's merely means it
        stops being auto-refreshed.
        """
        row = self.db.execute("SELECT insights FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row or not row["insights"]:
            return "user"
        try:
            topics = json.loads(row["insights"]).get("topics") or []
        except (TypeError, ValueError):
            return "user"
        topics = [t.strip() for t in topics if isinstance(t, str) and t.strip()]
        # The same comparison the pipeline used to make, applied once here instead of on
        # every enrichment — order-insensitive, because row order is not JSON order.
        return "ai" if topics and sorted(set(topics)) == sorted(set(names)) else "user"

    # How many seen-guids one source remembers before FIFO prune.
    # The seen-set is the storm guard, so it MUST persist, but an unbounded set grows
    # without limit on a busy feed. Mirrors web_poll.MAX_SEEN_KEYS's reasoning (newest
    # kept); larger here because a feed legitimately carries more distinct items than a
    # single scraped page. A re-appearing very-old guid may re-fire once — the correct
    # trade against a table that grows forever.
    _MAX_SEEN_PER_SOURCE = 5000

    def _migrate_sources(self) -> None:
        """The WatchedSource store, added idempotently.

        Four tables + three item columns, all ``IF NOT EXISTS`` / column-presence guarded
        (knowledge.db has no schema-version counter — this matches `_init_schema`'s and
        `_migrate_tags_to_rows`'s idempotence discipline). ``source_seen`` carries the
        ``UNIQUE(source_id, guid)`` novelty gate; the twin index on ``items(source_id,
        guid)`` makes the same key queryable on the item itself (cross-feed dedupe reads
        it) and rejects a second item for one sighting even if a caller
        bypasses the seen-set. ``items.source_listed`` and ``removed_sources`` keep the Library's
        listing of what a removed source brought in (`listing.stamp_removed_source`)."""
        item_cols = {r[1] for r in self.db.execute("PRAGMA table_info(items)").fetchall()}
        # A source item's origin identity. Nullable so every native/imported row
        # (source_id/guid both NULL) stays valid — the partial UNIQUE index below only
        # binds rows that actually carry both.
        if "source_id" not in item_cols:
            add_column(self.db, "items", "source_id TEXT")
        if "guid" not in item_cols:
            add_column(self.db, "items", "guid TEXT")
        if "source_listed" not in item_cols:
            add_column(self.db, "items", "source_listed INTEGER")
        src_cols = {r[1] for r in self.db.execute("PRAGMA table_info(sources)").fetchall()}
        if src_cols and "last_escalations" not in src_cols:
            # Added after `sources` shipped, so it is a guarded ALTER rather than a DDL edit
            # (knowledge.db has no schema-version counter — same idempotence discipline as the
            # item columns above). The CREATE below carries it for a fresh database.
            add_column(self.db, "sources", "last_escalations TEXT NOT NULL DEFAULT '[]'")
        if src_cols and "listed" not in src_cols:
            add_column(self.db, "sources", "listed INTEGER")
        self.db.executescript("""
            -- A WatchedSource: user-library configuration, not harness state, so it
            -- lives here in knowledge.db beside the items it produces. `spec`/`budget` are
            -- per-kind JSON; the runtime rollups (last_poll_at/health_status/…) are
            -- engine-written so the UI can show a source's health without re-polling it.
            CREATE TABLE IF NOT EXISTS sources (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                provider TEXT NOT NULL,
                kind TEXT NOT NULL,
                spec TEXT NOT NULL DEFAULT '{}',
                enrichment TEXT NOT NULL DEFAULT 'full',
                poll_interval_secs INTEGER NOT NULL DEFAULT 3600,
                budget TEXT NOT NULL DEFAULT '{}',
                item_type TEXT NOT NULL DEFAULT 'bookmark',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_by TEXT NOT NULL DEFAULT 'user',
                last_poll_at TEXT,
                next_poll_at TEXT,
                last_new_count INTEGER DEFAULT 0,
                health_status TEXT DEFAULT 'ok',
                last_error_summary TEXT DEFAULT '',
                -- The tiers the last poll had to climb, or was refused: a render
                -- escalation is the expensive one, and an escalation nobody
                -- can see is indistinguishable from a cheap poll. JSON array of strings.
                last_escalations TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                listed INTEGER
            );

            CREATE INDEX IF NOT EXISTS idx_sources_enabled ON sources(enabled);

            -- One opaque provider-defined cursor per source: {etag,last_modified},
            -- {since_ts}, {mtime_signatures}, … The engine never interprets it — it hands
            -- the stored blob back to poll() and persists whatever comes out, atomically
            -- with the seen-set delta. One row per source, so id is the PK.
            CREATE TABLE IF NOT EXISTS source_cursors (
                source_id TEXT PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
                cursor TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            -- The seen-set / novelty gate: the storm guard. The composite PK is the
            -- UNIQUE(source_id, guid) constraint — an INSERT OR IGNORE that changes no row
            -- is a repeat sighting. ON DELETE CASCADE so deleting a source reclaims its set.
            CREATE TABLE IF NOT EXISTS source_seen (
                source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
                guid TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                PRIMARY KEY (source_id, guid)
            );

            CREATE INDEX IF NOT EXISTS idx_source_seen_source ON source_seen(source_id);

            -- The same (source_id, guid) key on the item itself. Partial (both non-NULL) so
            -- native items — which leave both NULL — are exempt: SQLite treats NULLs as
            -- distinct, so a plain UNIQUE would still admit unlimited native rows, but the
            -- partial index makes the intent explicit and keeps the index small.
            CREATE UNIQUE INDEX IF NOT EXISTS idx_items_source_guid
                ON items(source_id, guid)
                WHERE source_id IS NOT NULL AND guid IS NOT NULL;

            -- The cross-source merge lookup. NOT unique: two different sources
            -- legitimately hold the same canonical URL for a moment (the merge collapses
            -- them), and native/imported bookmarks may share a URL with a source item.
            -- Partial, so the index only carries rows a source wrote.
            CREATE INDEX IF NOT EXISTS idx_items_source_url
                ON items(url)
                WHERE source_id IS NOT NULL;
        """)
        self.db.execute(listing.REMOVED_SOURCES_DDL)
        # A watched folder keeps each of its files as the kind it is, so its row states no item
        # type (``create_source``). One an earlier version saved stated the type its notes were
        # made as, which nothing reads now; cleared, so every folder's row reads the same.
        from personalclaw.knowledge_providers.dir_source import DirSourceProvider

        self.db.execute(
            "UPDATE sources SET item_type = '' WHERE provider = ? AND item_type != ''",
            (DirSourceProvider(None).name,),
        )
        self.db.commit()

    # ── WatchedSource store ─────────────────────────────────────────────────────────

    def create_source(
        self,
        *,
        name: str,
        provider: str,
        kind: str,
        spec: dict | None = None,
        enrichment: str = "full",
        poll_interval_secs: int = 3600,
        budget: dict | None = None,
        item_type: str = "",
        enabled: bool = True,
        created_by: str = "user",
        listed: bool | None = None,
    ) -> str:
        """Persist a WatchedSource row and return its ``src-<8hex>`` id, or, for a source
        the system makes, its provider's id (:func:`system_source_id`).

        ``item_type`` is the kind of item each of the source's sightings becomes, for a source
        whose sightings carry their text (a feed's entries, a page's); ``""`` states none, and
        the engine makes such a sighting a bookmark. A watched folder states none: its
        sightings are files, each kept as the kind it is. ``listed`` says whether the Library
        lists what it brings in; ``None`` leaves that to its kind."""
        sid = system_source_id(provider) if created_by == "system" else f"src-{uuid4().hex[:8]}"
        now = utc_now_iso()
        self.db.execute(
            "INSERT INTO sources (id, name, provider, kind, spec, enrichment, "
            "poll_interval_secs, budget, item_type, enabled, created_by, "
            "created_at, updated_at, listed) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                sid,
                name,
                provider,
                kind,
                json.dumps(spec or {}),
                enrichment,
                int(poll_interval_secs),
                json.dumps(budget or {}),
                item_type,
                1 if enabled else 0,
                created_by,
                now,
                now,
                listing.listed_column(listed),
            ),
        )
        self.db.commit()
        return sid

    def _serialize_source(self, row) -> dict:
        d = dict(row)
        for key in ("spec", "budget"):
            val = d.get(key)
            try:
                d[key] = json.loads(val) if val else {}
            except (TypeError, ValueError):
                d[key] = {}
        raw_esc = d.get("last_escalations")
        try:
            parsed = json.loads(raw_esc) if raw_esc else []
        except (TypeError, ValueError):
            parsed = []
        d["last_escalations"] = [str(x) for x in parsed] if isinstance(parsed, list) else []
        d["enabled"] = bool(d.get("enabled"))
        d["listed"] = None if d.get("listed") is None else bool(d["listed"])
        return d

    def get_source(self, source_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        return self._serialize_source(row) if row else None

    def delete_source(self, source_id: str) -> bool:
        """Remove a source and what it keeps to poll (its cursor and the guids it has seen, by
        their foreign keys). Every item it added stays: an item's ``source_id`` then names a
        source that is gone, as an item a merge brought in can. Each of those items keeps the
        Library's answer for it, stamped in the same transaction as the delete
        (`listing.stamp_removed_source`). Answers whether it was there."""
        with self.db.transaction():
            row = self.db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
            if row is None:
                return False
            listing.stamp_removed_source(self.db, self._serialize_source(row))
            self.db.execute("DELETE FROM sources WHERE id = ?", (source_id,))
        return True

    def list_sources(self, *, enabled_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM sources"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY created_at"
        return [self._serialize_source(r) for r in self.db.execute(sql).fetchall()]

    #: The `sources` columns a user may edit after creation, and how each is coerced on the
    #: way in. Deliberately a CLOSED map rather than "whatever keys the caller sent": the
    #: same row carries the engine's own rollups (`health_status`, `last_escalations`,
    #: `last_poll_at`, the cursor's twin), and a generic setter would let an edit path
    #: overwrite a poll's verdict with whatever a client believed it to be.
    #:
    #: `provider`/`kind` are NOT here on purpose. They decide which provider polls the row
    #: and therefore what its `spec` even means, so changing them in place would silently
    #: reinterpret a validated spec against a different validator — that is a new source,
    #: not an edit.
    _EDITABLE_SOURCE_FIELDS: dict[str, Callable[[Any], Any]] = {
        "name": str,
        "enabled": lambda v: 1 if v else 0,
        "enrichment": str,
        "poll_interval_secs": int,
        "spec": lambda v: json.dumps(v or {}),
        "budget": lambda v: json.dumps(v or {}),
        "listed": listing.listed_column,
    }

    def update_source(self, source_id: str, **fields: Any) -> dict | None:
        """Patch a WatchedSource's user-owned fields; return the updated row (None if gone).

        Partial by construction — an absent key is untouched, so a caller flipping
        ``budget.allow_render`` cannot blank a name it never sent. Raises ``KeyError`` on a
        field outside :data:`_EDITABLE_SOURCE_FIELDS` rather than ignoring it: an edit that
        silently does nothing is the shape of bug where a UI reports success and the row
        never moved.
        """
        unknown = sorted(set(fields) - set(self._EDITABLE_SOURCE_FIELDS))
        if unknown:
            raise KeyError(f"not an editable source field: {', '.join(unknown)}")
        if self.get_source(source_id) is None:
            return None
        if fields:
            cols = ", ".join(f"{k} = ?" for k in fields)
            vals = [self._EDITABLE_SOURCE_FIELDS[k](v) for k, v in fields.items()]
            self.db.execute(
                f"UPDATE sources SET {cols}, updated_at = ? WHERE id = ?",
                (*vals, utc_now_iso(), source_id),
            )
            self.db.commit()
        return self.get_source(source_id)

    def get_source_cursor(self, source_id: str) -> str:
        """The opaque cursor last persisted for a source (empty string if never polled)."""
        row = self.db.execute(
            "SELECT cursor FROM source_cursors WHERE source_id = ?", (source_id,)
        ).fetchone()
        return row["cursor"] if row else ""

    def record_poll(
        self,
        source_id: str,
        *,
        cursor: str,
        new_count: int,
        health_status: str = "ok",
        error_summary: str = "",
        next_poll_at: str = "",
        escalations: list[str] | None = None,
    ) -> None:
        """Persist the poll's outcome: the new cursor + the source's runtime rollups.

        Called AFTER the poll's new items (each written by :meth:`create_typed_item` with
        its seen-row, in that item's own committed txn). The seen-set is already durable,
        so a crash the instant before this call re-yields the same items next poll and the
        UNIQUE gate drops them — exactly-once persist on top of at-least-once poll.
        The cursor upsert + rollup update share one txn so the engine's view of a source
        never shows a fresh cursor against stale rollups.

        ``escalations`` are the tiers this poll had to climb, OVERWRITTEN per poll
        rather than appended: they describe the last poll's cost, and an ever-growing list on
        a row the UI reads would be a log in a rollup column. Recorded on the success path too
        — an escalation that only surfaced on failure would make the expensive-but-working
        case the invisible one."""
        now = utc_now_iso()
        with self.db.held():
            self.db.execute("BEGIN")
            try:
                self.db.execute(
                    "INSERT INTO source_cursors (source_id, cursor, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(source_id) DO UPDATE SET cursor = excluded.cursor, "
                    "updated_at = excluded.updated_at",
                    (source_id, cursor, now),
                )
                self.db.execute(
                    "UPDATE sources SET last_poll_at = ?, next_poll_at = ?, last_new_count = ?, "
                    "health_status = ?, last_error_summary = ?, last_escalations = ?, "
                    "updated_at = ? WHERE id = ?",
                    (
                        now,
                        next_poll_at or None,
                        int(new_count),
                        health_status,
                        error_summary,
                        json.dumps([str(e) for e in (escalations or [])]),
                        now,
                        source_id,
                    ),
                )
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        self._prune_seen(source_id)

    def _prune_seen(self, source_id: str) -> None:
        """FIFO-cap the seen-set at ``_MAX_SEEN_PER_SOURCE``. Keeps the newest by
        first_seen_at; a re-appearing very-old guid may re-fire once, which is the correct
        trade against an unbounded table on a busy feed."""
        self.db.execute(
            "DELETE FROM source_seen WHERE source_id = ? AND guid NOT IN ("
            "SELECT guid FROM source_seen WHERE source_id = ? "
            "ORDER BY first_seen_at DESC LIMIT ?)",
            (source_id, source_id, self._MAX_SEEN_PER_SOURCE),
        )
        self.db.commit()

    def _load_graph(self):
        self.graph.clear()
        for row in self.db.execute("SELECT id, name, entity_type FROM entities"):
            self.graph.add_node(row["id"], name=row["name"], entity_type=row["entity_type"])
        for row in self.db.execute(
            "SELECT id, source_id, target_id, relation_type, weight FROM entity_relations"
        ):
            self.graph.add_edge(
                row["source_id"],
                row["target_id"],
                id=row["id"],
                relation_type=row["relation_type"],
                weight=row["weight"],
            )

    def create_typed_item(
        self,
        *,
        item_type: str,
        title: str,
        content: str = "",
        tags=None,
        url: str = "",
        provider: str = "native",
        summary: str = "",
        source_id: str = "",
        guid: str = "",
        extra: dict | None = None,
    ) -> str | None:
        """Create one logical-document typed item (note/gist/bookmark/…) directly.

        This is the one logical document the typed UI + agents work with: it carries
        the first-class fields (type, url, word_count) and is NOT chunked (chunking is
        an embedding-pipeline detail). ``extra`` may set any other first-class column
        (mime_type, file_path, …).

        When ``source_id`` AND ``guid`` are both supplied (a
        :class:`~personalclaw.knowledge.source_engine.SourceEngine` writing a polled
        feed item), the ``source_seen`` novelty gate is folded into the SAME
        transaction as the item insert: a first sighting inserts the seen row + the
        item atomically and returns the id; a repeat sighting (the ``UNIQUE`` index /
        composite PK rejects it) rolls back and returns ``None`` — the exactly-once
        persist that makes an at-least-once poll (a crash between item-persist and
        cursor-persist re-yields items) harmless. Native callers omit both and always
        get an id (contract unchanged)."""
        item_id = str(uuid4())
        now = utc_now_iso()
        # Tags are rows now. Normalized here so the caller's shape (list[str], possibly
        # with blanks/dupes) can't reach storage — the public contract is unchanged.
        tag_names = _clean_tag_names(tags)
        word_count = len((content or "").split())
        extra = extra or {}
        is_source_item = bool(source_id and guid)
        # Canonicalize a bookmark's URL at the storage boundary so dedup is consistent
        # regardless of caller (HTTP handler, agent tool, provider) and tracking-param /
        # trailing-slash variants of the same page collapse to one item. EVERY source item
        # is canonicalized too, whatever its item_type: the cross-source merge key
        # is this same canonical form, so normalizing here is what lets
        # `find_item_by_merge_key` be one indexed equality instead of a full scan that
        # re-canonicalizes every candidate row.
        if url and (item_type == "bookmark" or is_source_item):
            url = normalize_url(url)
        # `kind` (the TAXONOMY axis) and `item_type` (the INGESTION axis) do not share a
        # vocabulary — `note`/`bookmark` are item_types, `fact` is a kind — so NOTHING is
        # mirrored in general; mirroring everything would invent a contract the taxonomy
        # explicitly denies (`semantics.KINDS`, "conflating the two would make 'how did this
        # arrive' and 'what sort of knowledge is it' the same field").
        #
        # The one overlap that MUST be persisted is a SYNTHESIZED item_type.
        # `semantics.check_persist` asks `SYNTHESIZED_KINDS` of the `kind` COLUMN, and an
        # unset `kind` reads as `"fact"` downstream — so a synthesized item created here
        # would slip the citation requirement for the rest of its life, and an unsourced
        # synthesis is indistinguishable from a confident guess once it is being retrieved as
        # fact. That is reachable, not hypothetical: a watched source carries a free-form
        # `item_type` and re-polls on a timer, which is precisely the guess that accumulates
        # unattended. `logical_key` is derived in the same breath because
        # `set_item_identity` — the only other writer of `kind` — never leaves the pair
        # half-set, and that column is the persist path's idempotency lookup.
        from personalclaw.knowledge import semantics

        kind = item_type if item_type in semantics.SYNTHESIZED_KINDS else ""
        logical_key = semantics.logical_key(kind, title) if kind else ""
        with self.db.held():
            self.db.execute("BEGIN")
            try:
                if is_source_item:
                    # The novelty gate IS the storm guard: the INSERT-or-ignore into the
                    # UNIQUE seen-set is what makes a page that changes every render fire at most
                    # once. Do it FIRST, inside the item's txn — if the guid was already seen,
                    # bail before writing a duplicate item (no dup) and before touching the FTS.
                    cur = self.db.execute(
                        "INSERT OR IGNORE INTO source_seen (source_id, guid, first_seen_at) "
                        "VALUES (?, ?, ?)",
                        (source_id, guid, now),
                    )
                    if cur.rowcount == 0:
                        self.db.execute("ROLLBACK")
                        return None
                try:
                    self.db.execute(
                        "INSERT INTO items (id, title, content, item_type, summary, status, url, "
                        "word_count, provider, source_id, guid, kind, logical_key, "
                        "created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            item_id,
                            title,
                            content,
                            item_type,
                            summary,
                            url,
                            word_count,
                            provider,
                            source_id or None,
                            guid or None,
                            kind or None,
                            logical_key or None,
                            now,
                            now,
                        ),
                    )
                except sqlite3.IntegrityError:
                    # The never-pruned item-level UNIQUE(source_id, guid) backstop fired: this
                    # source+guid already has an item even though the FIFO-capped seen-set had
                    # forgotten it (a very-old guid re-appearing after the ~5000-entry prune).
                    # Roll back and dedup rather than crash the poll — the item index is the
                    # authoritative persist gate, the seen-set is the storm guard on top.
                    self.db.execute("ROLLBACK")
                    return None
                self._write_item_tags(item_id, tag_names, source="user", now=now)
                rowid = self.db.execute(
                    "SELECT rowid FROM items WHERE id = ?", (item_id,)
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO items_fts (rowid, title, content, tags) VALUES (?, ?, ?, ?)",
                    (rowid, title, content, _fts_tags(tag_names)),
                )
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        if extra:
            self.update_item(item_id, **extra)
            self.db.commit()
        # A NEW indexed document, so the derived graph is stale. Marked here rather
        # than on entry because both `return None` paths above rolled back and wrote nothing:
        # a watermark moved for a write that then failed would run the maintenance pass over
        # an unchanged library on every tick, forever.
        from personalclaw.knowledge import maintenance

        maintenance.mark_dirty(reason=f"create {item_type}")
        return item_id

    def find_source_item(self, source_id: str, guid: str) -> dict | None:
        """The item a source already wrote for this ``guid``, or None.

        The read side of the ``(source_id, guid)`` identity that ``create_typed_item``
        writes: a MUTABLE source (a watched directory) needs to reach the EXISTING row
        for a re-index or an archive, and the partial UNIQUE index makes that lookup
        single-row by construction. Archived rows are included on purpose — a deleted
        file that comes back must revive its original item, not mint a second one.
        """
        if not (source_id and guid):
            return None
        row = self.db.execute(
            "SELECT * FROM items WHERE source_id = ? AND guid = ?", (source_id, guid)
        ).fetchone()
        return self._serialize_item(row) if row else None

    def source_items_at(self, provider: str, path: str) -> list[dict]:
        """The live items the *provider*'s sources took in whose guid is *path*, or ends with
        ``/`` and *path*, compared without regard to case.

        A watched folder's guid is the file's path inside the folder, so ``outline.md`` finds
        ``Talks/outline.md`` and ``Talks/outline.md`` finds itself: what a person means when
        she names one of her notes by its file name. Archived items (the file is gone) are left
        out; the caller decides what more than one match means."""
        rel = path.strip().strip("/")
        if not (provider and rel):
            return []
        rows = self.db.execute(
            "SELECT items.* FROM items JOIN sources ON sources.id = items.source_id "
            "WHERE sources.provider = ? AND COALESCE(items.is_archived, 0) = 0 "
            "AND (items.guid = ? COLLATE NOCASE OR items.guid LIKE ? ESCAPE '\\') "
            "ORDER BY items.guid",
            (provider, rel, "%/" + _like_escape(rel)),
        ).fetchall()
        return self._serialize_items(rows)

    def source_has_seen(self, source_id: str, guid: str) -> bool:
        """Whether *source_id* has had a sighting of *guid*: its seen-set holds it, or an item
        was made of it (the seen-set is capped and forgets its oldest; the item does not).

        The novelty gate's question, asked before a sighting is read, so one the gate would
        refuse costs no read: a feed offers its whole document again whenever it changed."""
        if not (source_id and guid):
            return False
        row = self.db.execute(
            "SELECT 1 FROM source_seen WHERE source_id = ? AND guid = ? "
            "UNION ALL SELECT 1 FROM items WHERE source_id = ? AND guid = ? LIMIT 1",
            (source_id, guid, source_id, guid),
        ).fetchone()
        return row is not None

    def mark_source_seen(self, source_id: str, guid: str) -> bool:
        """Record that *source_id* has now seen *guid*, writing NO item.

        The other half of the cross-source merge: when a second feed carries a story the
        library already holds, no item is written — but that source must still remember the
        sighting, or every subsequent poll would re-offer it and re-run the merge forever
        (the storm the seen-set exists to stop, arriving through the one path that skips
        ``create_typed_item``'s folded-in gate). Returns True when this was a first sighting.
        """
        if not (source_id and guid):
            return False
        cur = self.db.execute(
            "INSERT OR IGNORE INTO source_seen (source_id, guid, first_seen_at) "
            "VALUES (?, ?, ?)",
            (source_id, guid, utc_now_iso()),
        )
        self.db.commit()
        return cur.rowcount > 0

    def find_item_by_merge_key(self, merge_key: str, *, exclude_source_id: str = "") -> dict | None:
        """The existing SOURCE item whose canonical URL is *merge_key* (cross-feed dedupe).

        Scoped to rows a source wrote (``source_id IS NOT NULL``) — a hand-saved bookmark
        that happens to share a URL is the user's own item and must not silently acquire
        feed attributions. ``exclude_source_id`` keeps a source from merging against
        itself: within one source, identity is the guid the source itself asserted, and two
        of its rows sharing a URL means the source called them different items.

        Oldest-first, so the FIRST source to carry a story owns the item and every later
        feed becomes an attribution on it. That ordering is what makes the outcome
        independent of which source happened to poll first inside one cycle.
        """
        if not merge_key:
            # An item with no derivable cross-source identity. Never a wildcard match: see
            # ``source_identity.merge_key`` — empty means "keep both", not "match anything".
            return None
        row = self.db.execute(
            "SELECT * FROM items WHERE url = ? AND source_id IS NOT NULL "
            "AND (? = '' OR source_id != ?) ORDER BY created_at, id LIMIT 1",
            (merge_key, exclude_source_id or "", exclude_source_id or ""),
        ).fetchone()
        return self._serialize_item(row) if row else None

    def record_also_seen_in(self, item_id: str, *labels: str) -> bool:
        """Add cross-source attributions to an existing item's metadata.

        ``file_metadata['also_seen_in']`` is a list of strings, the same shape as the
        provider-facing :attr:`~personalclaw.knowledge_providers.base.SourceItem.also_seen_in`
        field, so an engine-derived attribution and a provider-declared one are one
        vocabulary rather than two shapes a reader has to branch on.

        The write is ADDITIVE and idempotent: a story seen in three feeds names all three,
        and re-merging the same source is a no-op. Replacing the list instead of appending
        is the failure mode this is written against — an item that names only the feed it
        arrived in FIRST is indistinguishable from one whose second sighting was silently
        dropped, which is precisely the duplicate-vs-merge distinction the list exists to show.
        Returns True when the item's attributions changed.
        """
        item = self.get_item(item_id)
        if not item:
            return False
        wanted = [str(x).strip() for x in labels if str(x).strip()]
        if not wanted:
            return False
        meta = item.get("file_metadata")
        meta = dict(meta) if isinstance(meta, dict) else {}
        current = meta.get("also_seen_in")
        seen = [str(x) for x in current if str(x).strip()] if isinstance(current, list) else []
        added = [lbl for lbl in wanted if lbl not in seen]
        if not added:
            return False
        meta["also_seen_in"] = seen + added
        self.update_item(item_id, file_metadata=meta)
        self.db.commit()
        return True

    def archive_source_item(self, item_id: str, *, deleted_at: str = "") -> bool:
        """Archive a source item whose upstream copy is gone, stamping when.

        This is deliberately the ONLY thing the engine can do about an upstream delete,
        and it is an UPDATE — never a DELETE. Once the file is gone from the watched
        directory the library row is the last remaining copy of what the user had, so
        removing it would destroy data on a filesystem event the user may not even have
        meant (a moved folder, an unmounted volume, a synced-away directory). Archived
        items already drop out of retrieval/FTS scope everywhere, so the item stops
        surfacing without being lost, and ``source_deleted_at`` on the item's metadata
        records exactly when the source stopped carrying it.
        """
        item = self.get_item(item_id)
        if not item:
            return False
        meta = item.get("file_metadata")
        meta = dict(meta) if isinstance(meta, dict) else {}
        meta["source_deleted_at"] = deleted_at or utc_now_iso()
        # touch=False: the source vanishing is not the user editing the item, so it must
        # not masquerade as recent user activity in "Last updated" / recency ordering.
        self.update_item(item_id, touch=False, is_archived=1, file_metadata=meta)
        self.db.commit()
        return True

    def forget_source_item(self, source_id: str, guid: str) -> bool:
        """Drop a source item (with the entities only it named) AND its ``source_seen`` row, in
        one transaction.

        The counterpart to :meth:`archive_source_item`, for the opposite kind of upstream.
        A watched directory is not ours: its file may be back tomorrow, so the library row
        is archived and the sighting remembered. An in-app MIRROR (the ``artifact://``
        source) is derived state whose upstream we DO own —
        once the artifact is deleted through the app nothing can revive it, so an archived
        row would be a permanently unrevivable orphan sitting in the store.

        Both writes are required and neither is optional. Deleting only the item would
        leave the ``(source_id, guid)`` seen row, and
        :meth:`create_typed_item`'s novelty gate would then refuse to index an artifact
        re-created under the same slug — forever, silently. Deleting only the seen row
        would leave the mirror. One transaction is what makes "the sighting never happened"
        atomic. A watched folder asks it too, for a note an earlier scan took in through a link
        out of the folder (``DirSourceProvider._withdraw``): that sighting should never have
        happened either. Returns True when an item was actually removed.

        The transaction takes the database's write lock before it reads anything
        (``SharedConnection.transaction``). Begun deferred, it read the item first and asked for
        the lock at its first delete, and when another connection had written the store in
        between, as the store's compaction does from one of its own, SQLite refused that delete
        at once ("database is locked") rather than wait: the artifact was gone and stayed
        searchable.
        """
        if not (source_id and guid):
            return False
        with self.db.transaction():
            row = self.db.execute(
                "SELECT id FROM items WHERE source_id = ? AND guid = ?", (source_id, guid)
            ).fetchone()
            if row:
                self._delete_item_cascade(row["id"])
                self._drop_orphan_entities()
            self.db.execute(
                "DELETE FROM source_seen WHERE source_id = ? AND guid = ?", (source_id, guid)
            )
        if row:
            self._load_graph()
            # Same delete as `delete_item`, reached from a source poll instead of the
            # UI. Guarded by `row` on purpose: a call for a guid this source never wrote
            # removes no item, so there is nothing for a maintenance pass to reconcile.
            # (`archive_source_item`, the other source-side write, needs no call of its own:
            # it goes through `update_item(is_archived=1)`, which is on the allowlist.)
            from personalclaw.knowledge import maintenance

            maintenance.mark_dirty(reason="forget source item")
        return bool(row)

    def get_item(self, item_id):
        row = self.db.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return self._serialize_item(row) if row else None

    def find_active_by_url(self, url: str):
        """Return an existing active item whose canonical URL matches, or None. Used to
        dedup bookmarks (re-saving the same link returns the original). The lookup URL is
        normalized the same way create stores it, so trailing-slash / tracking-param
        variants of one page dedup against each other."""
        if not url:
            return None
        canon = normalize_url(url)
        row = self.db.execute(
            "SELECT * FROM items WHERE url = ? AND status = 'active' "
            "ORDER BY created_at LIMIT 1",
            (canon,),
        ).fetchone()
        return self._serialize_item(row) if row else None

    def find_active_by_source_file(self, rel: str) -> list[dict]:
        """The active items a watched source took from a file at *rel*: its path inside the
        source's folder, or the tail of that path down to the file's own name. What a chat's
        mention of a note's file resolves against, which may name the file alone
        (``dir_source.note_file``)."""
        rel = (rel or "").strip().strip("/")
        if not rel:
            return []
        rows = self.db.execute(
            "SELECT * FROM items WHERE status = 'active' AND COALESCE(is_archived, 0) = 0 "
            "AND source_id IS NOT NULL AND (guid = ? OR substr(guid, -?) = ?)",
            (rel, len(rel) + 1, "/" + rel),
        ).fetchall()
        return [self._serialize_item(row) for row in rows]

    def find_active_by_file_hash(self, content_hash: str):
        """Return an existing active item whose stored file content_hash matches, or None.
        Used to dedup byte-identical re-uploads. Never an item a watched source made of a file
        (``source_id`` set): that item follows its file, archived when the file goes, so an
        upload handed it would go with a file in someone's folder."""
        if not content_hash:
            return None
        row = self.db.execute(
            "SELECT * FROM items WHERE status = 'active' AND source_id IS NULL "
            "AND json_extract(file_metadata, '$.content_hash') = ? "
            "ORDER BY created_at LIMIT 1",
            (content_hash,),
        ).fetchone()
        return self._serialize_item(row) if row else None

    def find_fuzzy_dup_candidates(self, item_id: str, *, limit: int = 25) -> list[dict]:
        """Tier-two dedup prefilter: active, non-archived items of the SAME type as ``item_id``
        that carry an embedding, EXCLUDING the item itself — the small candidate set the pure
        ``dedup.resolve_duplicate`` then scores by filename+cosine+date-gate. Returns lean
        dicts carrying the fields the resolver reads (id/title/file_path/summary/item_type/
        word_count/processing_status/created_at) PLUS the DECODED embedding vector (the normal
        serializer strips it — the resolver needs the raw floats for cosine). Cheap SQL narrows
        by type so the Python cosine loop stays bounded; ordered newest-first, capped.

        Only items whose vector the model that wrote ``item_id``'s wrote too: two models'
        vectors at one width compare and score a cosine that means nothing, and this cosine
        decides which copy the ingest archives. (One that records no model is compared only with
        others that record none: :meth:`EmbeddingFingerprint.recorded`.)"""
        from personalclaw.knowledge.embedder import bytes_to_floats

        anchor = self.db.execute(
            "SELECT item_type, embedding_model_id, embedding_provider FROM items WHERE id = ?",
            (item_id,),
        ).fetchone()
        if anchor is None:
            return []
        item_type, model_id, provider = tuple(anchor)
        fp = EmbeddingFingerprint.recorded(model_id, provider)
        rows = self.db.execute(
            "SELECT id, title, file_path, summary, item_type, word_count, "
            "LENGTH(content) AS content_len, "
            "processing_status, created_at, embedding "
            "FROM items WHERE status = 'active' AND COALESCE(is_archived, 0) = 0 "
            f"AND item_type = ? AND embedding IS NOT NULL AND id != ? AND {ITEM_FRESH_PREDICATE} "
            "ORDER BY created_at DESC LIMIT ?",
            (item_type, item_id, *fp.params, max(1, int(limit))),
        ).fetchall()
        out: list[dict] = []
        for r in rows:
            d = dict(r)
            d["embedding"] = bytes_to_floats(d.get("embedding") or b"")
            out.append(d)
        return out

    def find_duplicates(self, item_id: str, *, limit: int = 25) -> list[dict]:
        """Near-duplicates of *item_id*, STRONGEST MATCH FIRST — the surfacing half of dedup.

        Uses the same `dedup.resolve_duplicate` scorer as the ingest-time pipeline rather than
        inventing a second notion of "duplicate": the resolver already encodes the real rule
        (filename/title similarity AND cosine AND the same series-date token), and a second
        heuristic here would disagree with the ingest-time dedup in ways nobody could explain.

        🔴 IT DOES **NOT** REUSE `find_fuzzy_dup_candidates`, AND THAT IS THE POINT OF THIS
        METHOD'S SHAPE. That prefilter is `ORDER BY created_at DESC LIMIT ?` — a deliberate,
        correct bound for the INGEST path, where the anchor is the row being ingested right now
        and a bounded Python cosine loop matters. Read on demand for a UI, the same cap silently
        answers a DIFFERENT question: it spends the caller's `limit` on *how many items are even
        looked at*, newest first, so a duplicate that is not among the N newest same-type embedded
        items is never scored at all. Measured on a 32-item library: an exact-title pair scoring
        `is_dup=True`, `filename_sim=1.0`, `cosine=0.9950` returned `[]` at the shipped default
        `limit=25` — and the route caps `limit` at 50, so past ~50 items the panel whose entire job
        is to say "a second copy exists" said "no duplicates" permanently. That is the SECOND
        silent-empty path on this one surface (the first was the `is_duplicate` typo below), and
        both fail the same way: the honest answer and the broken answer are the same empty list.

        So the scan is now bounded by the RULE instead of by recency, in two phases:

        1. The filename leg over the WHOLE eligible corpus — cheap title/path columns only, no
           `LIMIT`, no blob reads. `dedup.filename_similarity` at `dedup.FILENAME_SIM_MIN`, the
           resolver's own metric at the resolver's own number.
        2. Embeddings decoded and cosine scored ONLY for what survives phase 1. This is strictly
           less blob work than before (which decoded up to 25 unconditionally) while being
           unbounded in reach: to be missed now you would need the anchor's own title to be
           <85% similar to the duplicate's, which is exactly the case the rule calls "not a dup".

        `limit` therefore caps RESULTS — what the route and the UI have always meant by it.

        Returns lean dicts (`id`, `title`, `item_type`, `created_at`, `word_count`, `reason`,
        `similarity`, `title_similarity`) — never the embedding, which is megabytes of floats no
        caller needs. Items without an embedding are simply absent: an un-embedded item cannot be
        scored, and guessing from titles alone is how a merge UI proposes destroying two unrelated
        documents. So are the items whose vector another model wrote: their cosine with
        this one means nothing. :meth:`duplicates_not_compared` counts those, and the panel says
        how many.
        """
        from personalclaw.knowledge.dedup import resolve_duplicate
        from personalclaw.knowledge.embedder import bytes_to_floats

        _COLS = (
            "id, title, file_path, summary, item_type, word_count, "
            "LENGTH(content) AS content_len, processing_status, created_at, embedding"
        )
        anchor_row = self.db.execute(
            f"SELECT {_COLS} FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        if anchor_row is None:
            return []
        anchor = dict(anchor_row)
        anchor["embedding"] = bytes_to_floats(anchor.get("embedding") or b"")
        if not anchor["embedding"]:
            return []

        # Phase 1 — the free leg, over everything, and only the candidates holding a vector the
        # anchor's model wrote (the ingest prefilter's rule), so the two paths agree on
        # WHICH items are comparable; they differ only in how many they are willing to score.
        gated, _elsewhere = self._title_matches(item_id)
        if not gated:
            return []

        # Phase 2 — the paid leg, only for those. Chunked so a library with hundreds of
        # near-identically-titled items cannot trip sqlite's variadic-parameter ceiling.
        scored: list[tuple[float, float, dict]] = []
        for start in range(0, len(gated), 400):
            batch = gated[start : start + 400]
            placeholders = ",".join("?" * len(batch))
            for row in self.db.execute(
                f"SELECT {_COLS} FROM items WHERE id IN ({placeholders})", batch
            ).fetchall():
                cand = dict(row)
                cand["embedding"] = bytes_to_floats(cand.get("embedding") or b"")
                try:
                    verdict = resolve_duplicate(cand, anchor)
                except Exception:
                    logger.debug("dup scoring failed for %s", cand.get("id"), exc_info=True)
                    continue
                # 🔴 `verdict.is_dup`, read DIRECTLY. This was
                # `getattr(verdict, "is_duplicate", False)` — a field `DupVerdict` does not have,
                # so the default won on every comparison and `find_duplicates` returned an empty
                # list for EVERY input, however identical the two items were. Found by driving it:
                # a pair with `filename_sim=1.0` and `cosine=0.9949` scored `is_dup=True` and
                # still surfaced nothing. The three tests that existed were all negative or vacuous
                # (no-embedding, unknown-item, and a never-return-the-embedding loop that iterated
                # ZERO rows), so the inert half read as covered. The other consumer of this verdict
                # (`pipeline/runner.py`) had it right all along.
                #
                # The `getattr` indirection is what made a typo silent, so it is gone rather than
                # spelled correctly: an attribute access on a dataclass RAISES when the name is
                # wrong, which is the behaviour a scorer's verdict field deserves.
                if not verdict.is_dup:
                    continue
                scored.append(
                    (
                        verdict.cosine,
                        verdict.filename_sim,
                        {
                            "id": cand["id"],
                            "title": cand.get("title") or "",
                            "item_type": cand.get("item_type") or "",
                            "created_at": cand.get("created_at") or "",
                            "word_count": cand.get("word_count") or 0,
                            # 🪤 THE REASON IS PER-CANDIDATE, NOT THE RULE'S NAME. It used to be
                            # `verdict.reason`, which on the positive branch is the one constant
                            # string "fuzzy dup (filename+cosine+date-gate)" for every row in
                            # existence — so the UI's stated purpose for showing it ("the scorer's
                            # own account of the match … so a destructive merge is reviewable")
                            # was carried by text that reviews nothing and is identical whether
                            # the match scored 0.90 or 1.00. The two numbers the verdict already
                            # measured were dropped on the floor here. They now travel, both as
                            # this sentence and as fields, and they are what the list is ordered
                            # by — so "strongest first" is a claim the payload can be checked
                            # against instead of a docstring's word.
                            "reason": _dup_reason(verdict.filename_sim, verdict.cosine),
                            "similarity": round(verdict.cosine, 4),
                            "title_similarity": round(verdict.filename_sim, 4),
                        },
                    )
                )
        # Strongest first: cosine leads (the semantic leg is the one that separates a re-download
        # from a rewrite), filename similarity breaks ties, then id for a stable total order.
        scored.sort(key=lambda t: (-t[0], -t[1], t[2]["id"]))
        return [d for _, _, d in scored[: max(1, int(limit))]]

    def _title_matches(self, item_id: str) -> tuple[list[str], list[str]]:
        """``(comparable, not comparable)`` ids of the items a duplicate of *item_id* could be by
        its title: active, unarchived, the same type, holding a vector, and titled within
        ``dedup.FILENAME_SIM_MIN`` of it — split by whether their vector can be compared with
        *item_id*'s. It can when both record the same model (recording none is a space of its
        own); another model's cannot, since no cosine between the two means anything.
        """
        from personalclaw.knowledge.dedup import FILENAME_SIM_MIN, filename_similarity

        anchor = self.db.execute(
            "SELECT title, file_path, item_type, embedding_model_id, embedding_provider "
            "FROM items WHERE id = ?",
            (item_id,),
        ).fetchone()
        if anchor is None:
            return [], []
        title, file_path, item_type, model_id, provider = tuple(anchor)
        name = title or file_path or ""
        mine = EmbeddingFingerprint.recorded(model_id, provider)
        comparable: list[str] = []
        elsewhere: list[str] = []
        for r in self.db.execute(
            "SELECT id, title, file_path, embedding_model_id, embedding_provider FROM items "
            "WHERE status = 'active' AND COALESCE(is_archived, 0) = 0 "
            "AND item_type = ? AND embedding IS NOT NULL AND id != ?",
            (item_type, item_id),
        ).fetchall():
            if filename_similarity(r["title"] or r["file_path"] or "", name) < FILENAME_SIM_MIN:
                continue
            theirs = EmbeddingFingerprint.recorded(r["embedding_model_id"], r["embedding_provider"])
            (comparable if theirs == mine else elsewhere).append(r["id"])
        return comparable, elsewhere

    def duplicates_not_compared(self, item_id: str) -> int:
        """How many items titled like *item_id* :meth:`find_duplicates` could not compare with it,
        because the model that embedded one did not embed the other. The duplicates panel says
        so, so its "no duplicates" is not read as "none exists"."""
        has_vector = self.db.execute(
            "SELECT 1 FROM items WHERE id = ? AND embedding IS NOT NULL", (item_id,)
        ).fetchone()
        return len(self._title_matches(item_id)[1]) if has_vector else 0

    def merge_items(self, keep_id: str, merge_id: str, *, relink_citations: bool = True) -> dict:
        """Fold *merge_id* into *keep_id*, then delete it. Returns what moved.

        The survivor inherits **both** items' collection memberships, tags and entity
        mentions — that is the whole point: a merge must not quietly lose the curation a user
        did on the copy that happens to lose. Mirrors `merge_entities`' shape (delete the rows
        that would violate the composite PK, then redirect the rest) because sqlite has no
        `INSERT OR IGNORE … SELECT` that also updates.

        Refuses to merge an item into itself — a self-merge would run the cascade delete on
        the survivor and destroy the very item it was asked to keep.

        The inheritance also covers the two inbound references it previously dropped —
        typed item relations and per-marker citations — because they are what make this a
        STORE concern rather than a row swap. *relink_citations* is the "offer to relink"
        half of the warn-before-apply contract: with it, attributions that named the merged
        copy are re-pointed at the survivor (whose body now holds the cited text); without
        it they stay pointed at an id that no longer exists, which the citation table
        deliberately permits and which a caller may legitimately prefer.
        """
        if not keep_id or not merge_id or keep_id == merge_id:
            raise ValueError("merge_items needs two distinct item ids")
        for iid in (keep_id, merge_id):
            if self.db.execute("SELECT 1 FROM items WHERE id = ?", (iid,)).fetchone() is None:
                raise ValueError(f"no such item {iid!r}")

        moved = {
            "collections": 0,
            "tags": 0,
            "mentions": 0,
            "annotations": 0,
            "relations": 0,
            "citations": 0,
        }
        # Read before the rows move — see `delete_item`.
        neighbours = self._vault_neighbours(merge_id) + self._vault_neighbours(keep_id)
        with self.db.held():
            self.db.execute("BEGIN")
            try:
                # Collections: drop the pairs the survivor already has, then redirect the rest.
                self.db.execute(
                    "DELETE FROM collection_items WHERE item_id = ? AND collection_id IN "
                    "(SELECT collection_id FROM collection_items WHERE item_id = ?)",
                    (merge_id, keep_id),
                )
                cur = self.db.execute(
                    "UPDATE collection_items SET item_id = ? WHERE item_id = ?", (keep_id, merge_id)
                )
                moved["collections"] = cur.rowcount or 0

                self.db.execute(
                    "DELETE FROM item_tags WHERE item_id = ? AND tag_id IN "
                    "(SELECT tag_id FROM item_tags WHERE item_id = ?)",
                    (merge_id, keep_id),
                )
                cur = self.db.execute(
                    "UPDATE item_tags SET item_id = ? WHERE item_id = ?", (keep_id, merge_id)
                )
                moved["tags"] = cur.rowcount or 0

                self.db.execute(
                    "DELETE FROM mentions WHERE item_id = ? AND entity_id IN "
                    "(SELECT entity_id FROM mentions WHERE item_id = ?)",
                    (merge_id, keep_id),
                )
                cur = self.db.execute(
                    "UPDATE mentions SET item_id = ? WHERE item_id = ?", (keep_id, merge_id)
                )
                moved["mentions"] = cur.rowcount or 0

                # Reading highlights follow the same rule as the rest of the curation: a merge
                # must not silently lose passages the user marked on the copy that loses. No
                # de-dup pass is needed — `annotations` is surrogate-keyed, so there is no
                # composite PK for a redirect to violate. The anchor may no longer resolve
                # against the survivor's body; the row still lists, which is why anchoring
                # failure is designed to degrade to "listed but not marked".
                cur = self.db.execute(
                    "UPDATE annotations SET item_id = ? WHERE item_id = ?", (keep_id, merge_id)
                )
                moved["annotations"] = cur.rowcount or 0

                # Relations discovered FROM the merged item now belong to the survivor, so the
                # graph edge keeps a live provenance link instead of dangling.
                self.db.execute(
                    "UPDATE entity_relations SET source_item_id = ? WHERE source_item_id = ?",
                    (keep_id, merge_id),
                )

                # The survivor keeps the STRONGER curation signal from either copy: a merge should
                # never demote something the user had favorited or already read.
                keep_row = self.db.execute(
                    "SELECT read_state, favorited FROM items WHERE id = ?", (keep_id,)
                ).fetchone()
                merge_row = self.db.execute(
                    "SELECT read_state, favorited FROM items WHERE id = ?", (merge_id,)
                ).fetchone()
                rank = {"unread": 0, "reading": 1, "read": 2}
                best_state = max(
                    (keep_row["read_state"] or "unread", merge_row["read_state"] or "unread"),
                    key=lambda s: rank.get(s, 0),
                )
                self.db.execute(
                    "UPDATE items SET read_state = ?, favorited = ? WHERE id = ?",
                    (
                        best_state,
                        1 if (keep_row["favorited"] or merge_row["favorited"]) else 0,
                        keep_id,
                    ),
                )

                # Typed ITEM-level edges follow the survivor on BOTH legs. Until this
                # existed the merge could not even complete for a related item: the cascade has
                # to delete these rows to satisfy the bare FK, so an unredirected merge either
                # raised or (once the cascade deleted them) silently destroyed the graph edge
                # that made the two items worth merging. Redirect, then let the cascade sweep
                # whatever is left.
                #
                # The collision rule is the composite PK (source, target, relation_type) plus
                # one case a PK cannot express: a redirect that would point an edge at itself.
                # Both legs therefore delete the losers first — the sibling idiom used for
                # collections/tags/mentions above — and the TARGET leg's `source_item_id = keep`
                # test is what catches the self-edge the SOURCE leg's update can create when the
                # two items already related to each other.
                self.db.execute(
                    "DELETE FROM item_relations WHERE source_item_id = ? AND ("
                    "  target_item_id = ? OR EXISTS ("
                    "    SELECT 1 FROM item_relations r2 WHERE r2.source_item_id = ?"
                    "      AND r2.target_item_id = item_relations.target_item_id"
                    "      AND r2.relation_type = item_relations.relation_type))",
                    (merge_id, keep_id, keep_id),
                )
                cur = self.db.execute(
                    "UPDATE item_relations SET source_item_id = ? WHERE source_item_id = ?",
                    (keep_id, merge_id),
                )
                moved["relations"] = cur.rowcount or 0
                self.db.execute(
                    "DELETE FROM item_relations WHERE target_item_id = ? AND ("
                    "  source_item_id = ? OR EXISTS ("
                    "    SELECT 1 FROM item_relations r2 WHERE r2.target_item_id = ?"
                    "      AND r2.source_item_id = item_relations.source_item_id"
                    "      AND r2.relation_type = item_relations.relation_type))",
                    (merge_id, keep_id, keep_id),
                )
                cur = self.db.execute(
                    "UPDATE item_relations SET target_item_id = ? WHERE target_item_id = ?",
                    (keep_id, merge_id),
                )
                moved["relations"] += cur.rowcount or 0

                if relink_citations:
                    # `chunk_index` is reset to -1 (the whole item) rather than carried across.
                    # The number indexed a chunk of the copy being deleted; the survivor's
                    # chunks are its own and are about to be recomputed, so keeping the integer
                    # would point the attribution at an unrelated passage — a citation that
                    # resolves to the WRONG text, which is worse than one that resolves to the
                    # item and says no more than that.
                    cur = self.db.execute(
                        "UPDATE item_citations SET source_item_id = ?, chunk_index = -1 "
                        "WHERE source_item_id = ?",
                        (keep_id, merge_id),
                    )
                    moved["citations"] = cur.rowcount or 0

                # The cascade owns the FTS 'delete' (it must carry exactly the indexed values,
                # read BEFORE item_tags rows go away) — reusing it is why this merge can't rot
                # the search index.
                self._delete_item_cascade(merge_id)
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        self._load_graph()
        # A merge is a delete plus a re-point: one item left the library and another
        # one's mentions/tags/chunks changed underneath it.
        from personalclaw.knowledge import maintenance

        maintenance.mark_dirty(reason="merge items")
        # As in `delete_item`: a merge re-points a third item's attribution and moves
        # edges onto the survivor, so every neighbour of either side has a page to re-render.
        self.rearm_vault_projection(keep_id, *neighbours)
        logger.info("merged knowledge item %s into %s: %s", merge_id, keep_id, moved)
        return moved

    # -- Structural restructure support -------------------------------------------
    #
    # The editing VERBS live in `knowledge/restructure.py`; what lives here is the part
    # that has to: the row-and-FTS truth. A snapshot/restore that did not own the
    # external-content FTS sync would desync the search index without raising (see the
    # `items_fts` comments), and "search still resolves after a restructure" is precisely
    # what the verbs promise.

    def add_item_relation(
        self,
        source_item_id: str,
        target_item_id: str,
        relation_type: str,
        *,
        confidence: float = 1.0,
        provenance: str = "extracted",
    ) -> bool:
        """Upsert one typed item→item edge. False when the inputs cannot make an edge.

        The store had no writer for `item_relations` at all — the only one was raw SQL
        inside an action provider — so a verb that wanted to link a split-off child back to
        its parent had no seam that also validated the vocabulary.

        Validation is `semantics.validate_relation`'s, not a second copy of it. That function
        was built and unit-tested with ZERO callers while this method re-implemented the two
        checks it already owned (self-edge, closed `RELATION_TYPES`) and silently skipped the
        two it did not: an unknown `provenance` was stored verbatim, and `confidence` was
        written unclamped — so `provenance: "vibes"` at `confidence: 7.0` was a storable row.
        One validator, one place the vocabulary is enforced. What stays HERE is the part only
        the store can do: both endpoints must be real rows, because a model-proposed `target`
        can name an item that does not exist and the foreign key would refuse it anyway —
        silently, mid-transaction, which reads exactly like a write that worked.
        """
        from personalclaw.knowledge import semantics

        relation, _refusal = semantics.validate_relation(
            source_item_id,
            target_item_id,
            relation_type,
            provenance=provenance,
            confidence=confidence,
        )
        if relation is None:
            return False
        for iid in (source_item_id, target_item_id):
            if self.db.execute("SELECT 1 FROM items WHERE id = ?", (iid,)).fetchone() is None:
                return False
        row = relation.to_dict()
        self.db.execute(
            "INSERT OR REPLACE INTO item_relations (source_item_id, target_item_id, "
            "relation_type, confidence, provenance, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                row["source_item_id"],
                row["target_item_id"],
                row["relation_type"],
                row["confidence"],
                row["provenance"],
                row["created_at"],
            ),
        )
        self.db.commit()
        # BOTH ends. The edge shows up in each page's `relations:` block and in the
        # other's as the reverse leg, and re-arming only the source would leave the target's
        # page silently one edge short — the one-sided-inventory shape.
        self.rearm_vault_projection(source_item_id, target_item_id)
        return True

    def set_item_identity(self, item_id: str, *, kind: str | None = None) -> dict:
        """Set an item's `kind` and recompute the derived `logical_key`. Returns both.

        🔴 Neither column is reachable through `update_item`: `_ITEM_COLUMNS` omits them, and
        that filter drops unknown keys SILENTLY, so `update_item(id, kind=...)` reports
        success and stores nothing. This is the writer, and it always recomputes
        `logical_key` from the row's CURRENT (kind, title) — which is why a retitle calls it
        too. `logical_key` is `{kind}:{normalized_title}` and it is the store's own inbound
        reference to the title: the persist provider's idempotency lookup keys on it, so a
        retitle that left it stale would let the next persist of the SAME record be admitted
        as a second item. "Inbound references follow a retitle" starts here.

        An unknown *kind* raises rather than storing an unrenderable value; the vocabulary is
        `semantics.KINDS`, whose only other enforcement point is the persist-time check.
        """
        from personalclaw.knowledge import semantics

        row = self.db.execute("SELECT title, kind FROM items WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise ValueError(f"no such item {item_id!r}")
        if kind is not None:
            if kind not in semantics.KINDS:
                raise ValueError(f"unknown kind {kind!r} — one of: {', '.join(semantics.KINDS)}")
            next_kind = kind
        else:
            next_kind = str(row["kind"] or "")
        key = semantics.logical_key(next_kind, str(row["title"] or ""))
        self.db.execute(
            "UPDATE items SET kind = ?, logical_key = ? WHERE id = ?",
            (next_kind or None, key or None, item_id),
        )
        self.db.commit()
        return {"kind": next_kind, "logical_key": key}

    def items_linking_to_title(self, title: str) -> list[dict]:
        """Items whose body carries a `[[title]]` wikilink to *title*.

        The wikilink is a REAL inbound reference and the only one that names an item by its
        TITLE rather than its id — `[[Old Title]]` in another item's prose simply stops
        resolving after a retitle, with nothing to raise and nothing to notice. The store
        needs to be able to enumerate them so a retitle can say what it would break before
        it breaks it. Matching is case-insensitive on the link target and tolerates the
        `[[Target|alias]]` form, mirroring the reader's own regex.
        """
        needle = " ".join(str(title or "").split())
        if not needle:
            return []
        rows = self.db.execute(
            "SELECT id, title, content FROM items WHERE content LIKE ? ESCAPE '\\'",
            (f"%[[{_like_escape(needle)}%",),
        ).fetchall()
        pattern = re.compile(r"\[\[" + re.escape(needle) + r"(?:\|[^\]]*)?\]\]", re.IGNORECASE)
        out: list[dict] = []
        for row in rows:
            hits = len(pattern.findall(str(row["content"] or "")))
            if hits:
                out.append({"id": row["id"], "title": row["title"], "links": hits})
        return out

    def rewrite_wikilinks(self, old_title: str, new_title: str) -> dict:
        """Repoint every `[[old_title]]` body reference at *new_title*. Returns what changed.

        Goes through `update_item` per item rather than one bulk UPDATE, because each rewrite
        changes indexed text and the FTS sync is per row. `touch=False`: the referring item's
        prose was corrected by someone else's retitle, and stamping it as user-edited would
        make a relink masquerade as the reader having just revised the note.
        """
        old = " ".join(str(old_title or "").split())
        new = " ".join(str(new_title or "").split())
        changed: list[str] = []
        if not old or not new or old == new:
            return {"items": 0, "links": 0, "item_ids": changed}
        pattern = re.compile(r"\[\[" + re.escape(old) + r"(\|[^\]]*)?\]\]", re.IGNORECASE)
        links = 0
        for ref in self.items_linking_to_title(old):
            row = self.db.execute("SELECT content FROM items WHERE id = ?", (ref["id"],)).fetchone()
            if row is None:
                continue
            body = str(row["content"] or "")
            # The alias half of `[[Target|alias]]` is the author's chosen display text and is
            # preserved verbatim — rewriting it would silently edit their prose, not the link.
            updated, count = pattern.subn(lambda m: f"[[{new}{m.group(1) or ''}]]", body)
            if not count:
                continue
            self.update_item(ref["id"], content=updated, touch=False)
            links += count
            changed.append(str(ref["id"]))
        return {"items": len(changed), "links": links, "item_ids": changed}

    def inbound_references(self, item_id: str) -> dict:
        """Everything that points AT *item_id*, for a warn-before-apply preview.

        Enumerated from the tables rather than from a hardcoded list of "the important ones":
        citations naming it as a source, typed relations on either leg, collection
        memberships, its own highlights, and title-keyed wikilinks. What a verb reports as
        BREAKABLE is a per-verb judgement (`restructure.py`); this is the raw inventory.
        """
        row = self.db.execute("SELECT title FROM items WHERE id = ?", (item_id,)).fetchone()
        title = str(row["title"] or "") if row is not None else ""
        cites = self.db.execute(
            "SELECT c.item_id AS item_id, c.marker AS marker, c.chunk_index AS chunk_index, "
            "i.title AS title FROM item_citations c LEFT JOIN items i ON i.id = c.item_id "
            "WHERE c.source_item_id = ? ORDER BY c.item_id, c.marker",
            (item_id,),
        ).fetchall()
        rels = self.db.execute(
            "SELECT source_item_id, target_item_id, relation_type FROM item_relations "
            "WHERE source_item_id = ? OR target_item_id = ? "
            "ORDER BY source_item_id, target_item_id, relation_type",
            (item_id, item_id),
        ).fetchall()
        return {
            "citations": [dict(r) for r in cites],
            "relations": [dict(r) for r in rels],
            "collections": self.collections_for_item(item_id),
            "annotations": len(self.list_annotations(item_id)),
            "wikilinks": self.items_linking_to_title(title),
        }

    #: Child tables a snapshot carries, as (table, predicate-column(s)). Kept as data so
    #: `snapshot_items` and `restore_items_snapshot` cannot drift apart — the failure mode
    #: of two hand-written lists is an undo that restores four of five tables and reports
    #: success, which is a WRONG undo and worse than none.
    _SNAPSHOT_TABLES: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("collection_items", ("item_id",)),
        ("mentions", ("item_id",)),
        ("annotations", ("item_id",)),
        # Both legs / both sides: a merge rewrites rows belonging to items OUTSIDE the
        # affected set (a third item's attribution is re-pointed at the survivor), so a
        # snapshot keyed only on the citing item would not carry the row it changed.
        ("item_relations", ("source_item_id", "target_item_id")),
        ("item_citations", ("item_id", "source_item_id")),
    )

    def snapshot_items(self, item_ids: Sequence[str]) -> dict:
        """The COMPLETE prior state of *item_ids*, as JSON-ready data.

        `existing` records which ids were real when the snapshot was taken, so a restore can
        tell "put this row back" from "this row is something the verb created and must go".
        Chunks and the ANN index are deliberately NOT captured: the restore re-derives them
        through the maintenance host exactly as the forward verb does, and a restored
        vector computed against text that has since changed is the same silent staleness the
        forward path exists to avoid.
        """
        ids = [str(i) for i in item_ids if i]
        rows: list[dict] = []
        existing: list[str] = []
        tags: dict[str, list[str]] = {}
        for iid in ids:
            row = self.db.execute("SELECT * FROM items WHERE id = ?", (iid,)).fetchone()
            if row is None:
                continue
            existing.append(iid)
            rows.append({k: _snapshot_value(row[k]) for k in row.keys()})
            tags[iid] = self._tags_for_item(iid)
        children: dict[str, list[dict]] = {}
        for table, columns in self._SNAPSHOT_TABLES:
            where = " OR ".join(f"{col} IN ({_placeholders(ids)})" for col in columns)
            params = tuple(ids) * len(columns)
            found = self.db.execute(
                f"SELECT * FROM {table} WHERE {where}", params
            ).fetchall()  # noqa: S608
            children[table] = [{k: _snapshot_value(r[k]) for k in r.keys()} for r in found]
        return {"ids": ids, "existing": existing, "items": rows, "tags": tags, "children": children}

    def restore_items_snapshot(self, snapshot: dict) -> dict:
        """Replay a :meth:`snapshot_items` payload. Returns what it put back.

        One transaction, so a half-applied undo cannot exist. Items the verb CREATED (present
        now, absent from `existing`) are deleted through the same cascade a delete uses, so
        the reverse direction cannot orphan what the forward direction was careful about.
        """
        ids = [str(i) for i in snapshot.get("ids") or []]
        if not ids:
            return {"items": 0, "created_removed": 0, "children": {}}
        existing = {str(i) for i in snapshot.get("existing") or []}
        rows = list(snapshot.get("items") or [])
        tags = dict(snapshot.get("tags") or {})
        children = dict(snapshot.get("children") or {})
        result: dict = {"items": 0, "created_removed": 0, "children": {}}
        with self.db.held():
            self.db.execute("BEGIN")
            try:
                # Anything the verb minted goes first, so its child rows are gone before the
                # snapshot's own rows are re-inserted and cannot collide on a composite PK.
                for iid in ids:
                    if iid in existing:
                        continue
                    if self.db.execute("SELECT 1 FROM items WHERE id = ?", (iid,)).fetchone():
                        self._delete_item_cascade(iid)
                        result["created_removed"] += 1
                for row in rows:
                    self._restore_item_row(row, tags.get(str(row.get("id")), []))
                    result["items"] += 1
                for table, columns in self._SNAPSHOT_TABLES:
                    where = " OR ".join(f"{col} IN ({_placeholders(ids)})" for col in columns)
                    self.db.execute(
                        f"DELETE FROM {table} WHERE {where}", tuple(ids) * len(columns)
                    )  # noqa: S608
                    restored = 0
                    for child in children.get(table, []):
                        cols = list(child)
                        placeholders = _placeholders(cols)
                        try:
                            self.db.execute(
                                f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) "  # noqa: S608
                                f"VALUES ({placeholders})",
                                tuple(_restore_value(child[c]) for c in cols),
                            )
                        except sqlite3.IntegrityError:
                            # A row whose OTHER endpoint has since been deleted by something
                            # outside this snapshot. Skipped rather than aborting the whole undo:
                            # restoring four of five relations beats refusing to restore the item.
                            logger.debug("undo skipped a %s row: %r", table, child, exc_info=True)
                            continue
                        restored += 1
                    result["children"][table] = restored
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        self._load_graph()
        return result

    def _restore_item_row(self, row: dict, tag_names: list[str]) -> None:
        """Put one snapshotted `items` row back, FTS included, keeping the listing inputs written
        since the snapshot (`listing.restored_row`). Caller owns the transaction."""
        item_id = str(row.get("id") or "")
        if not item_id:
            return
        current = self.db.execute(
            "SELECT rowid, title, content, source_listed, file_metadata FROM items WHERE id = ?",
            (item_id,),
        ).fetchone()
        row = listing.restored_row(self.db, row, current)
        cols = [c for c in row if c != "rowid"]
        values = [_restore_value(row[c]) for c in cols]
        if current is not None:
            # The 'delete' side must carry EXACTLY the indexed values, read before the tag
            # rows move — the same rule `update_item` and the cascade follow. A mismatch
            # corrupts the posting list silently and integrity-check does not see it.
            self.db.execute(
                "INSERT INTO items_fts (items_fts, rowid, title, content, tags) "
                "VALUES ('delete', ?, ?, ?, ?)",
                (
                    current["rowid"],
                    current["title"],
                    current["content"],
                    _fts_tags(self._tags_for_item(item_id)),
                ),
            )
            assignments = ", ".join(f"{c} = ?" for c in cols)
            self.db.execute(
                f"UPDATE items SET {assignments} WHERE id = ?",  # noqa: S608
                (*values, item_id),
            )
        else:
            columns = ", ".join(cols)
            self.db.execute(
                f"INSERT INTO items ({columns}) VALUES ({_placeholders(cols)})",  # noqa: S608
                tuple(values),
            )
        self._write_item_tags(item_id, list(tag_names), source="user")
        rowid = self.db.execute("SELECT rowid FROM items WHERE id = ?", (item_id,)).fetchone()[0]
        fresh = self.db.execute(
            "SELECT title, content FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        self.db.execute(
            "INSERT INTO items_fts (rowid, title, content, tags) VALUES (?, ?, ?, ?)",
            (rowid, fresh["title"], fresh["content"], _fts_tags(self._tags_for_item(item_id))),
        )

    # -- The undo journal ---------------------------------------------------------

    #: How many undo records survive. A restructure is undoable "within the session", and an
    #: unbounded journal would keep a full copy of every item a user has ever split for the
    #: life of the library — the snapshot holds item BODIES, so the cost is real.
    UNDO_KEEP = 25

    def save_undo(
        self, token: str, *, verb: str, item_id: str, summary: str, snapshot: dict
    ) -> None:
        """Record one undo point and prune the journal to :data:`UNDO_KEEP`."""
        self.db.execute(
            "INSERT OR REPLACE INTO restructure_undo "
            "(token, verb, item_id, summary, snapshot, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                token,
                verb,
                item_id,
                summary,
                json.dumps(snapshot),
                utc_now_iso(),
            ),
        )
        self.db.execute(
            "DELETE FROM restructure_undo WHERE token NOT IN ("
            "  SELECT token FROM restructure_undo ORDER BY created_at DESC, rowid DESC LIMIT ?)",
            (int(self.UNDO_KEEP),),
        )
        self.db.commit()

    def load_undo(self, token: str) -> dict | None:
        """One undo record with its snapshot parsed, or None."""
        row = self.db.execute("SELECT * FROM restructure_undo WHERE token = ?", (token,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        try:
            out["snapshot"] = json.loads(out["snapshot"] or "{}")
        except (json.JSONDecodeError, ValueError):
            return None
        return out

    def delete_undo(self, token: str) -> bool:
        """Drop one undo record. True when a row went away."""
        cur = self.db.execute("DELETE FROM restructure_undo WHERE token = ?", (token,))
        self.db.commit()
        return bool(cur.rowcount)

    def list_undo(self, *, limit: int = 25) -> list[dict]:
        """The journal, newest first, WITHOUT the snapshot bodies."""
        rows = self.db.execute(
            "SELECT token, verb, item_id, summary, created_at FROM restructure_undo "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        return [dict(r) for r in rows]

    # ── Extracted-content pool (node-graph engine) ──

    def add_extracted_content(
        self,
        item_id: str,
        node_type: str,
        *,
        backend: str = "",
        text: str = "",
        metadata: dict | None = None,
    ) -> str:
        """Append one node's output to an item's extracted-content pool. Returns its id."""
        ec_id = uuid4().hex
        now = utc_now_iso()
        self.db.execute(
            "INSERT INTO extracted_contents (id, item_id, node_type, backend, text, metadata, created_at) "  # noqa: E501
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (ec_id, item_id, node_type, backend, text or "", json.dumps(metadata or {}), now),
        )
        self.db.commit()
        return ec_id

    def get_extracted_contents(self, item_id: str) -> list[dict]:
        """All pooled node outputs for an item (oldest first), metadata parsed."""
        rows = self.db.execute(
            "SELECT * FROM extracted_contents WHERE item_id = ? ORDER BY created_at, rowid",
            (item_id,),
        ).fetchall()
        out: list[dict] = []
        for r in rows:
            d = dict(r)
            try:
                d["metadata"] = json.loads(d.get("metadata") or "{}")
            except (json.JSONDecodeError, ValueError):
                d["metadata"] = {}
            out.append(d)
        return out

    def clear_extracted_contents(self, item_id: str) -> None:
        """Drop an item's pool (e.g. before a re-ingest)."""
        self.db.execute("DELETE FROM extracted_contents WHERE item_id = ?", (item_id,))
        self.db.commit()

    # -- Chunk index: additive per-item slices with their own embeddings ---------------

    def replace_chunks(self, item_id: str, chunks: list) -> int:
        """Replace an item's chunk rows with *chunks* (``knowledge.chunking.Chunk``),
        embedding each with *embedder* handled by the caller.

        The item's OWN whole-item embedding is untouched — chunks are additive. Delete-
        then-insert (not upsert) keeps the row set exactly in step with a re-chunk, so a
        shorter document after an edit never leaves stale tail chunks behind. ``embedding``
        is written pre-serialized on the Chunk (``.embedding`` bytes) or NULL. Caller owns
        no commit — this commits its own single statement batch. Returns rows written.

        Each row is stamped with the embedding selection active NOW, read through
        the one accessor the query path compares against, so a same-dimension model swap is
        detectable instead of silently scoring incomparable vectors. When nothing is bound
        the stamp is NULL — which is honest, and which the reader treats as "no staleness
        concept applies" rather than as a fresh vector.
        """
        # Drop the OLD chunk ids from the ANN index while they are still readable: a re-chunk
        # mints fresh uuids, so deleting only the new ids would leave every previous
        # generation's vectors behind as orphan candidates.
        self.vec_index.drop_item(item_id)
        self.db.execute("DELETE FROM chunks WHERE item_id = ?", (item_id,))
        fp = active_fingerprint()
        model_id, provider = fp.params if fp is not None else (None, None)
        rows = [
            (
                uuid4().hex,
                item_id,
                c.chunk_index,
                c.text,
                c.embedding,
                c.section,
                c.line_start,
                c.line_end,
                model_id,
                provider,
            )
            for c in chunks
        ]
        if rows:
            self.db.executemany(
                "INSERT INTO chunks "
                "(id, item_id, chunk_index, text, embedding, section, line_start, line_end, "
                "embedding_model_id, embedding_provider) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        # Write through to the ANN index on the same connection, immediately after the rows it
        # indexes. A failure here is swallowed by the index (an index write must never fail a
        # chunk write) and repaired by the next process's reconciliation.
        self.vec_index.sync_item(item_id, [(r[0], r[4]) for r in rows])
        # And to the user's own vector store, when one is bound. Per ITEM, which is what
        # makes a re-poll that added one document index exactly that document's chunks — there is
        # no full-reindex path here because there is no code that walks the corpus.
        _external_replace_item(item_id, rows)
        # The item's vectors just changed, so the similarity edges derived from the
        # previous generation are stale. Dropping the sweep marker puts the item back in the
        # similarity backlog; without it a re-chunk would keep its old content's neighbours
        # for good, because a sweep is once-per-item.
        self.clear_similarity_sweep(item_id)
        self.db.commit()
        if any(r[4] for r in rows):
            # Passages with vectors: an item that said it had no embeddings no longer can.
            self.retire_embedding_verdicts([item_id])
        return len(rows)

    def settle_embedding_verdicts(self) -> int:
        """Retire every no-embeddings verdict the item's own vectors already make false.

        Run as the store opens. A re-index from before the verdict's writers retired it gave such
        an item its vector and left "no embedding model is bound" standing, and nothing revisits
        an item that has a vector, so a library upgraded with one kept reporting it forever — to
        Doctor, to ``knowledge_search`` and on the item. Idempotent: one query that finds nothing
        once they are settled. Returns how many it settled.
        """
        from .searchability import UNSEARCHABLE

        rows = self.db.execute(
            "SELECT id FROM items WHERE processing_status = ? AND ("
            "COALESCE(LENGTH(embedding), 0) > 0 OR EXISTS (SELECT 1 FROM chunks c "
            "WHERE c.item_id = items.id AND c.embedding IS NOT NULL))",
            (UNSEARCHABLE,),
        ).fetchall()
        return self.retire_embedding_verdicts([r["id"] for r in rows]) if rows else 0

    def retire_embedding_verdicts(self, item_ids: Sequence[str]) -> int:
        """Clear the no-embeddings verdict of every item in *item_ids* that now holds a vector.

        The ingest runner records ``no_embedding_provider``/``not_indexed`` from what landed
        (``searchability.verdict_for_ingest``), and only a re-ingest re-derived it. The
        re-index and the chunk backfill give an existing item its vectors without re-ingesting
        it, so an item embedded that way went on saying "no embedding model is bound" to a
        user who had bound one. Its two writers call this after they write (``reembed_all``
        for the item vector, :meth:`replace_chunks` for the passages). Re-checked here against
        the rows, never taken from the caller: only a vector that is actually stored retires
        the verdict. The status and sentence it leaves are
        ``searchability.settled_after_embedding``'s, and the embed step reads ``done``.
        Returns how many items it settled.
        """
        from .searchability import EMBEDDING_REASONS, settled_after_embedding

        settled = 0
        for item_id in item_ids:
            row = self.db.execute(
                "SELECT processing_status, processing_error, file_metadata, "
                "COALESCE(LENGTH(embedding), 0) AS vector_bytes, "
                "(SELECT COUNT(*) FROM chunks c WHERE c.item_id = items.id "
                "AND c.embedding IS NOT NULL) AS vector_chunks FROM items WHERE id = ?",
                (item_id,),
            ).fetchone()
            if row is None or not (row["vector_bytes"] or row["vector_chunks"]):
                continue
            try:
                meta = json.loads(row["file_metadata"] or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(meta, dict):
                continue
            reason = str(meta.get("unsearchable_reason") or "")
            if reason not in EMBEDDING_REASONS:
                continue
            status, error = settled_after_embedding(
                str(row["processing_status"] or ""), row["processing_error"], reason
            )
            meta.pop("unsearchable_reason", None)
            phases = meta.get("node_phases")
            if isinstance(phases, dict) and "embed" in phases:
                from personalclaw.knowledge.pipeline.outcomes import done

                phases["embed"] = done().to_dict()
            self.update_item(
                item_id,
                processing_status=status,
                processing_error=error,
                file_metadata=meta,
                touch=False,
            )
            settled += 1
        if settled:
            self.db.commit()
        return settled

    def get_chunks(self, item_id: str, *, with_embedding: bool = False) -> list[dict]:
        """An item's chunks in order. The raw embedding BLOB is an internal detail, so it
        is decoded to a float list only when *with_embedding* is set (the retrieval path), with
        the model that wrote it (``embedding_model_id`` / ``embedding_provider``) so a
        caller comparing two chunks can tell whether one model wrote both; otherwise a
        lightweight ``has_embedding`` flag is returned instead."""
        cols = (
            "id, item_id, chunk_index, text, section, line_start, line_end, embedding, "
            "embedding_model_id, embedding_provider"
        )
        rows = self.db.execute(
            f"SELECT {cols} FROM chunks WHERE item_id = ? ORDER BY chunk_index",
            (item_id,),
        ).fetchall()
        out: list[dict] = []
        for r in rows:
            d = dict(r)
            raw = d.pop("embedding", None)
            if with_embedding:
                from personalclaw.knowledge.embedder import bytes_to_floats

                d["embedding"] = bytes_to_floats(raw) if raw else []
            else:
                d.pop("embedding_model_id", None)
                d.pop("embedding_provider", None)
                d["has_embedding"] = bool(raw)
            out.append(d)
        return out

    def reusable_chunk_vectors(self, item_id: str) -> dict[str, bytes]:
        """An item's chunk vectors that a re-chunk may carry forward, keyed by chunk TEXT.

        The read half of differential refresh: `embed_item_chunks` re-embeds only the sections
        `semantics.changed_sections` reports changed, and takes the vectors for the rest from
        here rather than paying the provider for them again.

        Two conditions, both load-bearing. A NULL embedding is excluded because there is no
        vector to carry. And the row's fingerprint must equal the selection active NOW
        (the `FRESH_PREDICATE` itself, so this cannot drift from what the query path calls
        comparable): carrying a vector from another model into a row that `replace_chunks`
        will stamp with the current model is precisely the mixed-model corruption the
        fingerprint exists to prevent. Nothing bound renders as ``('', '')`` through the same
        COALESCE the predicate uses, so a row written in that state is reusable in it and a
        row of unknown provenance is never reusable against a bound model.
        """
        from .embedding_fingerprint import FRESH_PREDICATE

        fp = active_fingerprint()
        model_id, provider = fp.params if fp is not None else ("", "")
        rows = self.db.execute(
            "SELECT c.text AS text, c.embedding AS embedding FROM chunks c "
            f"WHERE c.item_id = ? AND c.embedding IS NOT NULL AND {FRESH_PREDICATE}",
            (item_id, model_id, provider),
        ).fetchall()
        return {r["text"]: r["embedding"] for r in rows}

    def clear_chunks(self, item_id: str) -> None:
        """Drop an item's chunk rows (e.g. before a re-ingest)."""
        self.vec_index.drop_item(item_id)  # before the ids go away
        _external_drop_item(item_id)  # Same moment, same reason
        self.db.execute("DELETE FROM chunks WHERE item_id = ?", (item_id,))
        self.clear_similarity_sweep(item_id)  # Its vectors are gone; re-look later
        self.db.commit()

    # -- Per-marker citations ----------------------------------------------------

    def set_item_citations(self, item_id: str, citations: Sequence[Any]) -> int:
        """REPLACE the citing item's whole citation set, in one transaction.

        Replace, not append. A synthesized item is re-synthesized (retry, refreshed sources,
        a template change) and the new prose numbers its sources afresh: appending would leave
        the previous generation's markers behind, so ``[2]`` would resolve to two different
        sources and the older, wrong one would read as equally attributed. The delete and the
        inserts share a transaction so a failure mid-write cannot leave an item with NO
        attribution after it had some.

        Accepts :class:`~personalclaw.knowledge.citations.Citation` objects or plain dicts --
        the boundary is dicts on purpose, so this schema and the marker-parsing module stay
        mutually unaware. Note the field flip: a ``Citation``'s ``item_id`` is the SOURCE
        being cited, while *item_id* here is the item DOING the citing; a dict may name the
        source either way.

        Duplicate markers in the input collapse (last wins) rather than raising on the primary
        key, because the caller's list is derived from prose and a model can restate a marker.
        """
        rows: dict[int, tuple[str, int, str, int, str]] = {}
        for citation in citations:
            if isinstance(citation, dict):
                marker = int(citation.get("marker", 0) or 0)
                source_id = citation.get("source_item_id") or citation.get("item_id") or ""
                raw_chunk = citation.get("chunk_index", -1)
                excerpt = citation.get("excerpt", "") or ""
            else:
                marker = int(getattr(citation, "marker", 0) or 0)
                source_id = getattr(citation, "item_id", "") or ""
                raw_chunk = getattr(citation, "chunk_index", -1)
                excerpt = getattr(citation, "excerpt", "") or ""
            # Chunk 0 is a real chunk and falsy, so this is an explicit None check rather
            # than `raw_chunk or -1`, which would relabel every first chunk "whole item".
            chunk_index = -1 if raw_chunk is None else int(raw_chunk)
            rows[marker] = (item_id, marker, str(source_id), chunk_index, str(excerpt))

        with self.db.held():
            self.db.execute("BEGIN")
            try:
                self.db.execute("DELETE FROM item_citations WHERE item_id = ?", (item_id,))
                if rows:
                    self.db.executemany(
                        "INSERT INTO item_citations "
                        "(item_id, marker, source_item_id, chunk_index, excerpt) "
                        "VALUES (?, ?, ?, ?, ?)",
                        list(rows.values()),
                    )
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        return len(rows)

    def item_citations(self, item_id: str) -> list[dict]:
        """A citing item's attributions, ascending by marker.

        Marker order, not insertion order: the number is what the reader sees in the prose, so
        a list that does not ascend by it forces the caller to re-sort to render anything.
        """
        rows = self.db.execute(
            "SELECT marker, source_item_id, chunk_index, excerpt FROM item_citations "
            "WHERE item_id = ? ORDER BY marker",
            (item_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    # -- Intent outcomes (Tier-3, stored by value with a soft back-ref) -----------

    def record_intent_outcome(
        self,
        intent_id: str,
        *,
        intent_name: str = "",
        item_id: str | None = None,
        item_title: str = "",
        takeaway: str = "",
        fields: list | None = None,
    ) -> str:
        """Persist one intent match BY VALUE. ``item_id`` is a soft back-ref only.

        Replaces any prior outcome for the same (intent_id, item_id) pair so a
        re-run doesn't duplicate. Returns the outcome id.
        """
        if item_id is not None:
            self.db.execute(
                "DELETE FROM intent_outcomes WHERE intent_id = ? AND item_id = ?",
                (intent_id, item_id),
            )
        oid = uuid4().hex
        now = utc_now_iso()
        self.db.execute(
            "INSERT INTO intent_outcomes "
            "(id, intent_id, intent_name, item_id, item_title, takeaway, fields, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                oid,
                intent_id,
                intent_name,
                item_id,
                item_title,
                takeaway,
                json.dumps(fields or []),
                now,
            ),
        )
        self.db.commit()
        return oid

    @staticmethod
    def _serialize_outcome(row) -> dict:
        d = dict(row)
        try:
            d["fields"] = json.loads(d.get("fields") or "[]")
        except (json.JSONDecodeError, ValueError):
            d["fields"] = []
        return d

    def outcomes_for_intent(self, intent_id: str) -> list[dict]:
        """All recorded outcomes for an intent (newest first), fields parsed."""
        rows = self.db.execute(
            "SELECT * FROM intent_outcomes WHERE intent_id = ? ORDER BY created_at DESC, rowid DESC",  # noqa: E501
            (intent_id,),
        ).fetchall()
        return [self._serialize_outcome(r) for r in rows]

    def outcomes_for_item(self, item_id: str) -> list[dict]:
        """All intent outcomes that name this item as their source (newest first)."""
        rows = self.db.execute(
            "SELECT * FROM intent_outcomes WHERE item_id = ? ORDER BY created_at DESC, rowid DESC",
            (item_id,),
        ).fetchall()
        return [self._serialize_outcome(r) for r in rows]

    def outcomes_page(
        self, intent_id: str, *, limit: int, before: str = ""
    ) -> tuple[list[dict], str]:
        """One page of an intent's findings, newest first: at most *limit*, older than the finding
        *before* names when it is given. Answers the page and the ``before`` of the next, "" when
        this page is the last. A *before* that names no finding of the intent answers no page."""
        where, args = "intent_id = ?", [intent_id]
        if before:
            at = self.db.execute(
                "SELECT created_at, rowid FROM intent_outcomes WHERE id = ? AND intent_id = ?",
                (before, intent_id),
            ).fetchone()
            if at is None:
                return [], ""
            where += " AND (created_at < ? OR (created_at = ? AND rowid < ?))"
            args += [at[0], at[0], at[1]]
        rows = self.db.execute(
            f"SELECT * FROM intent_outcomes WHERE {where} "  # noqa: S608 - fixed clauses
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (*args, limit + 1),
        ).fetchall()
        page = [self._serialize_outcome(r) for r in rows[:limit]]
        return page, (str(page[-1]["id"]) if len(rows) > limit else "")

    def intent_last_found(self) -> dict[str, str]:
        """Map of intent_id → when it last kept a finding (its newest ``created_at``)."""
        rows = self.db.execute(
            "SELECT intent_id, MAX(created_at) AS at FROM intent_outcomes GROUP BY intent_id"
        ).fetchall()
        return {r["intent_id"]: str(r["at"] or "") for r in rows}

    def intent_outcome_counts(self) -> dict[str, int]:
        """Map of intent_id → number of recorded outcomes (for list badges)."""
        rows = self.db.execute(
            "SELECT intent_id, COUNT(*) AS n FROM intent_outcomes GROUP BY intent_id"
        ).fetchall()
        return {r["intent_id"]: r["n"] for r in rows}

    def delete_intent_outcomes(self, intent_id: str) -> int:
        """Drop all outcomes for an intent (when the intent itself is deleted)."""
        cur = self.db.execute("DELETE FROM intent_outcomes WHERE intent_id = ?", (intent_id,))
        self.db.commit()
        return cur.rowcount

    def clear_item_intent_outcomes(self, item_id: str) -> int:
        """Drop outcomes still sourced from this item (before a re-ingest re-records
        the current matches). Only outcomes whose back-ref is THIS item are removed —
        by-value outcomes orphaned by a deleted item (item_id NULL) are never touched.
        """
        cur = self.db.execute("DELETE FROM intent_outcomes WHERE item_id = ?", (item_id,))
        self.db.commit()
        return cur.rowcount

    def _serialize_item(self, row, *, tags: list[str] | None = None) -> dict:
        """Storage row → the typed-item API shape.

        Tags come from `item_tags` now, so this is an instance method rather than a
        staticmethod. Pass ``tags`` when the caller already batched them (list paths do,
        via :meth:`_tags_for_items`) — otherwise it issues one lookup for this item.
        Either way the emitted shape is unchanged: a plain ``list[str]``, which is what
        every consumer, every tool schema and the whole frontend already expect.
        ``source_listed`` stays in storage: it is a removed source's listing, not the item's.
        """
        d = dict(row)
        d.pop("source_listed", None)
        raw = d.pop("embedding", None)
        # The raw 384-float vector is an embedding-pipeline detail no API consumer
        # reads — shipping it would bloat every list/detail response (~40% of payload).
        # Responses carry only a `has_embedding` flag; the vector never leaves the DB.
        d["has_embedding"] = bool(raw)
        # Typed-item API shape: expose `type` (alias of the item_type storage
        # column), file_metadata/insights as parsed JSON, booleans as bool.
        d["type"] = d.get("item_type", "")
        for key in ("file_metadata", "insights"):
            val = d.get(key)
            if isinstance(val, str):
                try:
                    d[key] = json.loads(val) if val else {}
                except (json.JSONDecodeError, ValueError):
                    d[key] = {}
            elif val is None:
                d[key] = {}
        item_id = d.get("id") or ""
        d["tags"] = tags if tags is not None else self._tags_for_item(item_id)
        for key in ("is_pinned", "is_archived", "favorited"):
            d[key] = bool(d.get(key))
        # An item written before the curation columns landed reads NULL; the API
        # contract is the three-value enum, so normalize rather than leaking None.
        d["read_state"] = d.get("read_state") or "unread"
        d.setdefault("provider", "native")
        return d

    def _serialize_items(self, rows) -> list[dict]:
        """Serialize many rows with ONE tag query instead of one per row.

        The list surfaces render dozens of items at a time; a per-row lookup would make
        tag normalization an N+1 regression on the busiest read path in the library.
        """
        rows = list(rows)
        by_item = self._tags_for_items([r["id"] for r in rows if "id" in r.keys()])
        return [self._serialize_item(r, tags=by_item.get(r["id"], [])) for r in rows]

    def tags_are_all_ai_authored(self, item_id: str) -> bool:
        """True when the item has no tags, or every tag it has was written by a previous
        enrichment — i.e. when the AI may safely refresh them.

        This replaces the old inference in `pipeline/runner.py` (an ordered-list equality
        against the previous run's `insights.topics`). Recorded provenance is both
        order-independent and honest: a single user-added tag makes the whole set
        off-limits, which is the conservative direction — failing to refresh costs a
        stale tag, whereas overwriting costs the user's own work.
        """
        rows = self.db.execute(
            "SELECT source FROM item_tags WHERE item_id = ?", (item_id,)
        ).fetchall()
        return all((r["source"] or "user") == "ai" for r in rows)

    def _tags_for_item(self, item_id: str) -> list[str]:
        if not item_id:
            return []
        return [
            r["name"]
            for r in self.db.execute(
                "SELECT t.name FROM item_tags it JOIN tags t ON t.id = it.tag_id "
                "WHERE it.item_id = ? ORDER BY t.name",
                (item_id,),
            ).fetchall()
        ]

    def _tags_for_items(self, item_ids: list[str]) -> dict[str, list[str]]:
        """``{item_id: [tag names]}`` for many items in one query."""
        if not item_ids:
            return {}
        out: dict[str, list[str]] = {}
        # Chunked to stay under SQLite's variable limit (999 by default) on a big list.
        for start in range(0, len(item_ids), 500):
            chunk = item_ids[start : start + 500]
            placeholders = ",".join("?" * len(chunk))
            for row in self.db.execute(
                f"SELECT it.item_id, t.name FROM item_tags it "  # noqa: S608
                f"JOIN tags t ON t.id = it.tag_id "
                f"WHERE it.item_id IN ({placeholders}) ORDER BY t.name",
                chunk,
            ).fetchall():
                out.setdefault(row["item_id"], []).append(row["name"])
        return out

    def _write_item_tags(
        self, item_id: str, names: list[str], *, source: str = "user", now: str = ""
    ) -> None:
        """REPLACE an item's tags with *names*. Caller owns the transaction.

        Replace, not merge — `update_item(tags=[...])` has always been a replace, and a
        test pins it. Tag rows themselves are never deleted here: a tag surviving with no
        members is what makes the hierarchy stable (deleting the last tagged item would
        otherwise silently destroy a branch of the user's taxonomy).
        """
        now = now or utc_now_iso()
        self.db.execute("DELETE FROM item_tags WHERE item_id = ?", (item_id,))
        for name in names:
            self.db.execute(
                "INSERT OR IGNORE INTO tags (name, created_at) VALUES (?, ?)", (name, now)
            )
            row = self.db.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()
            self.db.execute(
                "INSERT OR IGNORE INTO item_tags (item_id, tag_id, source, added_at) "
                "VALUES (?, ?, ?, ?)",
                (item_id, row["id"], source, now),
            )

    _ITEM_COLUMNS = {
        "title",
        "content",
        "item_type",
        "summary",
        "embedding",
        "status",
        "updated_at",
        # typed-item fields
        "gist_language",
        "url",
        "url_title",
        "url_description",
        "mime_type",
        "file_size",
        "thumbnail_path",
        "file_path",
        "file_metadata",
        "word_count",
        "is_pinned",
        "is_archived",
        "insights",
        "ai_title",
        "title_source",
        "provider",
        # ingestion node-graph lifecycle
        "processing_status",
        "processing_error",
        # library curation
        "read_state",
        "favorited",
    }

    #: The fields whose change actually invalidates the derived index, so an
    #: `update_item` that touches one of them moves the graph-maintenance watermark and one
    #: that does not leaves the index clean.
    #:
    #: This is an ALLOWLIST rather than "everything except curation", and the reason is the
    #: DENY side, not the allow side: `embedding`, `insights`, `ai_title`,
    #: `processing_status` and `processing_error` are what the maintenance passes THEMSELVES
    #: write. Marking dirty on those would make every pass re-dirty the index it just
    #: cleaned, so `clear_up_to(snapshot)` would find `dirty_ts` past its snapshot every
    #: single time and the watermark could never go clean — a maintenance loop that runs
    #: forever at full cost and reports success. An allowlist cannot acquire that bug by a
    #: later column being added; a denylist acquires it by default.
    #:
    #: The rest of the deny side is derived or presentational bookkeeping: `updated_at` and
    #: `word_count` are computed FROM a change that is itself on this list, and
    #: `read_state`/`favorited`/`is_pinned` plus the file/url metadata columns change nothing
    #: any pass reads. `status`/`is_archived` ARE here because consolidation's candidate set
    #: is scoped to active items, so archiving one changes that set.
    _INDEX_AFFECTING_FIELDS = {
        "title",
        "content",
        "summary",
        "tags",
        "url",
        "item_type",
        "status",
        "is_archived",
    }

    def update_item(self, item_id, *, touch: bool = True, **fields):
        if not fields:
            return
        # `updated_at` tracks USER activity, so it powers an honest "Last updated" and
        # recency tie-break. Background enrichment writes (status transitions, insights,
        # tags, embedding) pass touch=False so machine processing doesn't masquerade as
        # the user having just edited the item.
        if touch:
            fields["updated_at"] = utc_now_iso()
        # Recompute word_count whenever content changes (file uploads backfill content
        # after create; edits change it) so it never goes stale — unless the caller set
        # it explicitly.
        if "content" in fields and "word_count" not in fields:
            fields["word_count"] = len((fields.get("content") or "").split())
        # `tags` is no longer an items column — pull it out and write rows instead. The
        # public signature is unchanged: callers still pass `tags=[...]`.
        tags_update = _clean_tag_names(fields["tags"]) if "tags" in fields else None
        tag_source = str(fields.pop("tag_source", "") or "user")
        safe = {k: v for k, v in fields.items() if k in self._ITEM_COLUMNS}
        if not safe and tags_update is None:
            return
        # Decided from what will ACTUALLY be written, and only acted on after the
        # commit below succeeds. `tags` is counted even though it is not a column, for the
        # same reason `fts_fields` counts it: the indexed value derives from the tag rows.
        # Both early returns above are deliberately upstream of this — a no-op PATCH must
        # leave the index clean, or the watermark says "there is graph work to do" for a call
        # that changed nothing and the pass runs over the whole library for nothing.
        index_changes = self._INDEX_AFFECTING_FIELDS & (
            set(safe) | ({"tags"} if tags_update is not None else set())
        )
        # Read old FTS values BEFORE the update. `tags` counts as an FTS field even
        # though it isn't a column, because the indexed value derives from the tag rows.
        fts_fields = {"title", "content"} & set(fields)
        if tags_update is not None:
            fts_fields.add("tags")
        old_row = None
        old_fts_tags = ""
        if fts_fields:
            old_row = self.db.execute(
                "SELECT rowid, title, content FROM items WHERE id = ?", (item_id,)
            ).fetchone()
            # The delete-side value MUST be exactly what was indexed, or FTS desyncs
            # silently: a mismatched 'delete' corrupts the posting list without raising,
            # and integrity-check does not detect it afterwards.
            old_fts_tags = _fts_tags(self._tags_for_item(item_id))
        cols = ", ".join(f"{k} = ?" for k in safe)
        vals = [json.dumps(v) if isinstance(v, (list, dict)) else v for v in safe.values()]
        with self.db.held():
            self.db.execute("BEGIN")
            try:
                if safe:
                    self.db.execute(
                        f"UPDATE items SET {cols} WHERE id = ?",  # noqa: S608
                        (*vals, item_id),
                    )
                if tags_update is not None:
                    self._write_item_tags(item_id, tags_update, source=tag_source)
                # Sync FTS: delete with OLD values, insert with NEW values
                if old_row:
                    self.db.execute(
                        "INSERT INTO items_fts (items_fts, rowid, title, content, tags) VALUES ('delete', ?, ?, ?, ?)",  # noqa: E501
                        (old_row["rowid"], old_row["title"], old_row["content"], old_fts_tags),
                    )
                    new_row = self.db.execute(
                        "SELECT title, content FROM items WHERE id = ?", (item_id,)
                    ).fetchone()
                    self.db.execute(
                        "INSERT INTO items_fts (rowid, title, content, tags) VALUES (?, ?, ?, ?)",
                        (
                            old_row["rowid"],
                            new_row["title"],
                            new_row["content"],
                            _fts_tags(self._tags_for_item(item_id)),
                        ),
                    )
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        if index_changes:
            from personalclaw.knowledge import maintenance

            maintenance.mark_dirty(reason="update " + ",".join(sorted(index_changes)))

    def _delete_item_cascade(self, item_id):
        """Delete item and its dependents without commit/graph reload (for batch use)."""
        row = self.db.execute(
            "SELECT rowid, title, content FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        if row:
            # Same rule as the update path: the 'delete' side must carry exactly the
            # indexed value, read BEFORE item_tags rows go away.
            self.db.execute(
                "INSERT INTO items_fts (items_fts, rowid, title, content, tags) VALUES ('delete', ?, ?, ?, ?)",  # noqa: E501
                (
                    row["rowid"],
                    row["title"],
                    row["content"],
                    _fts_tags(self._tags_for_item(item_id)),
                ),
            )
        self.db.execute("DELETE FROM item_tags WHERE item_id = ?", (item_id,))
        self.db.execute("DELETE FROM mentions WHERE item_id = ?", (item_id,))
        # The link-sweep marker is per-item bookkeeping and dies with the item; an orphan
        # row is invisible to the backlog query (which selects FROM items) but would
        # accumulate for the life of the library.
        self.db.execute("DELETE FROM mention_sweeps WHERE item_id = ?", (item_id,))
        self.db.execute("DELETE FROM entity_relations WHERE source_item_id = ?", (item_id,))
        # 🔴 Typed ITEM-level edges, on BOTH legs. This was the one inbound reference
        # nothing cleaned: `item_relations` declares `REFERENCES items(id)` with no
        # `ON DELETE`, `foreign_keys=ON` is set at open, and no `DELETE FROM item_relations`
        # existed anywhere in the package. Measured consequence: any item a synthesis had
        # written a typed relation for was UNDELETABLE and UNMERGEABLE — both `delete_item`
        # and `merge_items` raised `IntegrityError: FOREIGN KEY constraint failed`, because
        # the merge finishes through this same cascade. The failure was loud rather than
        # silent, which is why it survived: a store that refuses is not a store that rots.
        #
        # Deleted here rather than made `ON DELETE CASCADE` in the DDL because an existing
        # database's table is already created and a cascade added to the schema text would
        # bind only for stores created afterwards — the two would then disagree about
        # whether a delete is legal. `merge_items` REDIRECTS these rows before it reaches
        # this cascade, so a merge preserves the edge instead of dropping it.
        self.db.execute(
            "DELETE FROM item_relations WHERE source_item_id = ? OR target_item_id = ?",
            (item_id, item_id),
        )
        # Membership rows: `collection_items` has a FK on `collection_id` only, so nothing
        # — neither a cascade nor application code — removed the row when the ITEM went
        # away. `add_to_collection` refuses to create one for a missing item, so the orphan
        # was invisible to every writer and outlived the library.
        self.db.execute("DELETE FROM collection_items WHERE item_id = ?", (item_id,))
        # The item's OWN attributions (it is the citing side) die with it. The rows where it
        # is the CITED side (`source_item_id`) are deliberately left dangling — see the
        # `item_citations` DDL comment: an attribution must stay readable as "this claim
        # cited an item that is gone" rather than vanish. `merge_items` offers to relink
        # those to the survivor instead, which is the honest repair when the text moved.
        self.db.execute("DELETE FROM item_citations WHERE item_id = ?", (item_id,))
        self.db.execute("DELETE FROM extracted_contents WHERE item_id = ?", (item_id,))
        self.vec_index.drop_item(item_id)  # before the chunk ids go away
        _external_drop_item(item_id)  # Same moment, same reason
        self.db.execute("DELETE FROM chunks WHERE item_id = ?", (item_id,))
        # Intent outcomes are kept BY VALUE — only the soft back-ref is severed, so the
        # gathered insight survives the item's deletion.
        self.db.execute("UPDATE intent_outcomes SET item_id = NULL WHERE item_id = ?", (item_id,))
        self.db.execute("DELETE FROM items WHERE id = ?", (item_id,))

    def _drop_orphan_entities(self) -> None:
        """Delete every entity no item mentions and no relation names. Caller owns the
        transaction."""
        self.db.execute("""
            DELETE FROM entities WHERE id NOT IN (SELECT entity_id FROM mentions)
            AND id NOT IN (SELECT source_id FROM entity_relations)
            AND id NOT IN (SELECT target_id FROM entity_relations)
        """)

    def delete_item(self, item_id):
        # Collect the pages that will need re-rendering BEFORE the cascade takes the
        # rows away. Deleting an item removes its typed edges and its citations, which changes
        # what the NEIGHBOURS' pages must say while leaving their `items.updated_at` untouched
        # — so a projection keyed only on `updated_at` would leave every neighbour linking a
        # page that no longer exists. Measured, not theorised: driving the real maintenance host
        # left `[[Eviction-1d51c992]]` in a sibling's body after its item was deleted, and the
        # broken-link check is what reported it.
        neighbours = self._vault_neighbours(item_id)
        with self.db.held():
            self.db.execute("BEGIN")
            try:
                self._delete_item_cascade(item_id)
                self._drop_orphan_entities()
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        self._load_graph()
        # A delete is index-affecting in both directions: the item leaves the
        # consolidation candidate set, and the orphan-entity sweep above just changed the
        # entity graph the other passes read.
        from personalclaw.knowledge import maintenance

        maintenance.mark_dirty(reason="delete item")
        self.rearm_vault_projection(*neighbours)

    def _vault_neighbours(self, item_id: str) -> list[str]:
        """Every OTHER item whose projected page mentions *item_id* — relations and citations.

        Read before a delete or a merge, applied after the commit. Both legs of
        `item_relations` and both legs of `item_citations`, for the reason `_SNAPSHOT_TABLES`
        lists both: a one-sided read leaves the other side's page silently one edge short.
        """
        rows = self.db.execute(
            "SELECT source_item_id AS a, target_item_id AS b FROM item_relations "
            "WHERE source_item_id = ? OR target_item_id = ? "
            "UNION SELECT item_id AS a, source_item_id AS b FROM item_citations "
            "WHERE item_id = ? OR source_item_id = ?",
            (item_id, item_id, item_id, item_id),
        ).fetchall()
        out: set[str] = set()
        for row in rows:
            out.update({str(row["a"] or ""), str(row["b"] or "")})
        out.discard(item_id)
        out.discard("")
        return sorted(out)

    def clear_item_entities(self, item_id):
        """Drop this item's mention/relation rows + any now-orphan entities, WITHOUT
        deleting the item. The node-graph's entity stage calls this before re-writing
        so a re-ingest doesn't duplicate. Caller owns the commit (no BEGIN here)."""
        self.db.execute("DELETE FROM mentions WHERE item_id = ?", (item_id,))
        self.db.execute("DELETE FROM entity_relations WHERE source_item_id = ?", (item_id,))
        self._drop_orphan_entities()
        self._load_graph()

    @staticmethod
    def _not_embedded_by(fp: Any, active_dim: int | None) -> tuple[str, tuple[Any, ...]]:
        """``(where, params)`` over ``items``: an active, text-bearing item whose vector the model
        *fp* did not write — none at all, another model's or an unrecorded one, or (with
        ``active_dim``) this model's at a width it no longer produces."""
        where = (
            "status = 'active' AND (COALESCE(title,'') != '' OR COALESCE(content,'') != '') "
            f"AND (embedding IS NULL OR {ITEM_STALE_PREDICATE}"
        )
        params: list[Any] = [*fp.params]
        if active_dim:
            where += " OR LENGTH(embedding) != ?"
            params.append(active_dim * 4)
        return where + ")", tuple(params)

    def count_items_to_reembed(self, active_dim: int | None = None) -> int:
        """Active text-bearing items the model bound now has not embedded: 0 when none is bound.

        What the re-index re-embeds (:meth:`clear_stale_embeddings` then ``reembed_all(
        only_missing=True)``). It used to re-embed every item on every run, including the ones
        the bound model had embedded already, as memory's re-index no longer does.
        """
        fp = active_fingerprint()
        if fp is None:
            return 0
        where, params = self._not_embedded_by(fp, active_dim)
        row = self.db.execute(
            f"SELECT COUNT(*) AS n FROM items WHERE {where}", params  # noqa: S608 — fixed literal
        ).fetchone()
        return int(row["n"]) if row else 0

    def clear_stale_embeddings(self, active_dim: int | None = None) -> int:
        """Null the vector of every item the model bound now did not write. Returns how many.

        Cleared before the re-index re-embeds them (``reembed_all(only_missing=True)``), so no
        search or dedup compares one with that model's vectors meanwhile: at one width they would
        compare and score numbers that mean nothing. The items the model did write keep theirs.
        """
        fp = active_fingerprint()
        if fp is None:
            return 0
        where, params = self._not_embedded_by(fp, active_dim)
        cur = self.db.execute(
            "UPDATE items SET embedding = NULL, embedding_model_id = NULL, "  # noqa: S608
            f"embedding_provider = NULL WHERE embedding IS NOT NULL AND {where}",
            params,
        )
        self.db.commit()
        return cur.rowcount

    def count_items_missing_embedding(self) -> int:
        """Active items that carry embeddable text but have NO embedding — never embedded, or
        cleared by an INTERRUPTED re-index (``clear_stale_embeddings`` ran, then ``reembed_all``
        died before finishing). Ignores text-less items (nothing to embed) so a genuinely-empty
        item never reads as a backlog."""
        row = self.db.execute(
            "SELECT COUNT(*) AS n FROM items WHERE status = 'active' "
            "AND embedding IS NULL "
            "AND (COALESCE(title,'') != '' OR COALESCE(content,'') != '')"
        ).fetchone()
        return int(row["n"]) if row else 0

    #: The whitespace set ``chunking.chunk_text`` strips before deciding a document is
    #: empty. SQLite's ``TRIM`` strips ONLY spaces unless the set is spelled out, so a
    #: bare ``TRIM(content)`` would keep selecting a tab/newline-only item that the
    #: chunker then declines — a backlog entry that can never drain, which makes a
    #: "completed" backfill re-run forever instead of being a no-op.
    _CHUNKABLE_WHITESPACE = " \t\n\r\v\f"

    #: The backlog predicate, in ONE place: an item needs chunking when it is active,
    #: not archived, carries non-whitespace content, and owns no chunk rows. Both the
    #: COUNT and the batch selector share it so the count can never disagree with the
    #: work — the backfill's resume state IS this query, never a persisted cursor, so no
    #: crash window can leave a cursor claiming work that the rows say is done.
    _CHUNK_BACKLOG_WHERE = (
        "FROM items WHERE status = 'active' "
        "AND COALESCE(is_archived, 0) = 0 "
        "AND LENGTH(TRIM(COALESCE(content, ''), ?)) > 0 "
        "AND NOT EXISTS (SELECT 1 FROM chunks WHERE chunks.item_id = items.id) "
    )

    def count_items_missing_chunks(self) -> int:
        """How many items still need chunking.

        Zero means the library is fully chunked, so a boot hook costs one COUNT. An item
        leaves this backlog the instant its chunk rows commit, which is what makes an
        interrupted backfill resumable without remembering anything.
        """
        row = self.db.execute(
            f"SELECT COUNT(*) AS n {self._CHUNK_BACKLOG_WHERE}",  # noqa: S608 — fixed literal
            (self._CHUNKABLE_WHITESPACE,),
        ).fetchone()
        return int(row["n"]) if row else 0

    def items_missing_chunks(self, limit: int, after_id: str | None = None) -> list[dict]:
        """One bounded batch of the chunk backlog, as ``{id, content}`` in id order.

        ``after_id`` is an exclusive keyset cursor rather than an OFFSET: it bounds peak
        memory (item content is unbounded) AND guarantees forward progress past an item
        the chunker declines, which re-fetching the backlog head would loop on forever.
        """
        params: list[object] = [self._CHUNKABLE_WHITESPACE]
        cursor = ""
        if after_id:
            cursor = "AND items.id > ? "
            params.append(after_id)
        params.append(int(limit))
        rows = self.db.execute(
            f"SELECT id, content {self._CHUNK_BACKLOG_WHERE}{cursor}"  # noqa: S608
            "ORDER BY items.id ASC LIMIT ?",
            tuple(params),
        ).fetchall()
        return [{"id": r["id"], "content": r["content"] or ""} for r in rows]

    @staticmethod
    def _item_embed_one(embedder):
        """A single-text embed fn for *embedder*, used as ``embed_texts``' per-text fallback.

        Prefers ``.embed`` — literally the call ``embed_for_item`` makes once it has composed
        its text, so the vector is the same one. An embedder that exposes only
        ``embed_for_item`` (the shape this class's own docstring promises, and what the
        re-index tests pass) is adapted by handing it the ALREADY-composed text as the title:
        ``compose_item_text(composed, None)`` is ``composed`` for text that is already
        composed and stripped, so that vector is identical too. Returns None when the
        embedder offers neither, which ``embed_texts`` reports as "everything stays
        vector-less" — the same outcome the old per-item ``except Exception`` produced.
        """
        embed = getattr(embedder, "embed", None)
        if callable(embed):
            return embed
        for_item = getattr(embedder, "embed_for_item", None)
        if callable(for_item):
            return lambda text: for_item(text, None)
        return None

    #: The link backlog predicate, in ONE place so the COUNT and the batch selector can
    #: never disagree about what work remains — same discipline as
    #: ``_CHUNK_BACKLOG_WHERE``. An item needs a linker sweep when it is active, not
    #: archived, carries some text to match against, and has no ``mention_sweeps`` row.
    #:
    #: 🔴 The backlog is keyed on ``mention_sweeps``, NOT on "has no ``mentions`` rows".
    #: That reading looks equivalent and is a non-terminating trap: an item may
    #: legitimately name no known entity, so it would never gain a mention, never leave
    #: the backlog, and be re-linked on every tick — the host re-invokes a batched pass
    #: until it returns 0, so the head of the backlog would absorb every sub-batch and
    #: the tail would never be reached. The sweep row records that the linker LOOKED,
    #: which is the fact the backlog actually needs; whether it found anything is the
    #: ``mentions`` table's business.
    #:
    #: Text-less items are excluded rather than swept, mirroring
    #: ``count_items_missing_embedding``'s "ignores text-less items": there is nothing to
    #: match, so they are not work rather than work that always finds nothing.
    _LINK_BACKLOG_WHERE = (
        "FROM items WHERE status = 'active' "
        "AND COALESCE(is_archived, 0) = 0 "
        "AND (COALESCE(title,'') != '' OR COALESCE(summary,'') != '' "
        "OR COALESCE(content,'') != '') "
        "AND NOT EXISTS (SELECT 1 FROM mention_sweeps WHERE mention_sweeps.item_id = items.id) "
    )

    def count_items_missing_mention_sweep(self) -> int:
        """How many items the entity linker has never swept.

        Zero means every active text-bearing item has been through the deterministic
        alias linker at least once, so a maintenance tick costs one COUNT.
        """
        row = self.db.execute(
            f"SELECT COUNT(*) AS n {self._LINK_BACKLOG_WHERE}"  # noqa: S608 — fixed literal
        ).fetchone()
        return int(row["n"]) if row else 0

    def items_missing_mention_sweep(self, limit: int, after_id: str | None = None) -> list[dict]:
        """One bounded batch of the link backlog as ``{id, title, summary, content}``.

        Carries all three text fields because the linker matches entity names anywhere in
        an item, not just in its vector text — see ``link_backfill`` for why that is a
        superset of what the ingest path passes.

        ``after_id`` is an exclusive keyset cursor, so a caller that wants several batches
        within one run steps forward instead of re-reading the head.
        """
        params: list[object] = []
        cursor = ""
        if after_id:
            cursor = "AND items.id > ? "
            params.append(after_id)
        params.append(int(limit))
        rows = self.db.execute(
            f"SELECT id, title, summary, content {self._LINK_BACKLOG_WHERE}{cursor}"  # noqa: S608
            "ORDER BY items.id ASC LIMIT ?",
            tuple(params),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "title": r["title"] or "",
                "summary": r["summary"] or "",
                "content": r["content"] or "",
            }
            for r in rows
        ]

    def record_mention_sweep(self, item_id: str) -> None:
        """Mark *item_id* as swept by the entity linker. ``INSERT OR REPLACE`` so a
        re-sweep refreshes the timestamp rather than raising on the primary key."""
        self.db.execute(
            "INSERT OR REPLACE INTO mention_sweeps (item_id, swept_at) VALUES (?, ?)",
            (item_id, utc_now_iso()),
        )
        self.db.commit()

    # -- Item-similarity edges ----------------------------------------------------

    #: The similarity backlog predicate, in ONE place so the COUNT and the batch selector
    #: cannot disagree about what work remains — same discipline as ``_LINK_BACKLOG_WHERE``
    #: and ``_CHUNK_BACKLOG_WHERE``. An item needs a similarity sweep when it is active, not
    #: archived, has at least one EMBEDDED chunk to compare, and has no ``similarity_sweeps``
    #: row.
    #:
    #: 🔴 Keyed on ``similarity_sweeps``, NOT on "has no ``item_similarity_edges`` rows".
    #: Those look equivalent and the second does not terminate: an item may legitimately
    #: have no neighbour above the cosine floor, so it would never gain an edge, never leave
    #: the backlog, and be recomputed on every tick — and since the maintenance host
    #: re-invokes a batched pass until it returns 0, the head of the backlog would absorb
    #: every sub-batch and the tail would never be reached. This exact defect was measured
    #: and fixed for the entity linker: drain ``[2, 2, 2, 2, ...]`` instead of
    #: ``[2, 2, 1, 0]``. The sweep row records that the pass LOOKED, which is the fact the
    #: backlog needs; whether it found a neighbour is the edge table's business.
    #:
    #: Items with no embedded chunk are EXCLUDED rather than swept, mirroring
    #: ``_CHUNK_BACKLOG_WHERE``'s text-less exclusion: there is nothing to compare, so they
    #: are not work rather than work that always finds nothing. That exclusion is also what
    #: makes "after an item's chunks embed" true without a trigger — an item enters this
    #: backlog the moment its first chunk vector commits.
    _SIMILARITY_BACKLOG_WHERE = (
        "FROM items WHERE status = 'active' "
        "AND COALESCE(is_archived, 0) = 0 "
        "AND EXISTS (SELECT 1 FROM chunks WHERE chunks.item_id = items.id "
        "AND chunks.embedding IS NOT NULL) "
        "AND NOT EXISTS (SELECT 1 FROM similarity_sweeps "
        "WHERE similarity_sweeps.item_id = items.id) "
    )

    def count_items_missing_similarity_sweep(self) -> int:
        """How many items the similarity pass has never looked at.

        Zero means every active, embedded-chunk-bearing item has been through the kNN pass
        at least once, so a maintenance tick costs one COUNT.
        """
        row = self.db.execute(
            f"SELECT COUNT(*) AS n {self._SIMILARITY_BACKLOG_WHERE}"  # noqa: S608 — fixed literal
        ).fetchone()
        return int(row["n"]) if row else 0

    def items_missing_similarity_sweep(self, limit: int, after_id: str | None = None) -> list[str]:
        """One bounded batch of the similarity backlog, as item ids in id order.

        Ids only: the pass re-reads each item's chunk vectors anyway, and carrying item text
        it never uses would make peak memory O(batch x document size) for nothing.

        ``after_id`` is an exclusive keyset cursor rather than an OFFSET, so a caller taking
        several batches in one run steps forward instead of re-reading the head.
        """
        params: list[object] = []
        cursor = ""
        if after_id:
            cursor = "AND items.id > ? "
            params.append(after_id)
        params.append(int(limit))
        rows = self.db.execute(
            f"SELECT id {self._SIMILARITY_BACKLOG_WHERE}{cursor}"  # noqa: S608
            "ORDER BY items.id ASC LIMIT ?",
            tuple(params),
        ).fetchall()
        return [r["id"] for r in rows]

    def record_similarity_sweep(self, item_id: str) -> None:
        """Mark *item_id* as looked at by the similarity pass. ``INSERT OR REPLACE`` so a
        re-sweep refreshes the timestamp rather than raising on the primary key."""
        self.db.execute(
            "INSERT OR REPLACE INTO similarity_sweeps (item_id, swept_at) VALUES (?, ?)",
            (item_id, utc_now_iso()),
        )
        self.db.commit()

    def clear_similarity_sweep(self, item_id: str) -> None:
        """Drop *item_id*'s sweep marker so it re-enters the similarity backlog.

        Called when an item's chunk rows are replaced or cleared: its vectors changed, so
        the edges derived from them are stale and the pass must look again. Without this a
        re-chunked item would keep the edges of its previous content forever, because a
        sweep is once-per-item.
        """
        self.db.execute("DELETE FROM similarity_sweeps WHERE item_id = ?", (item_id,))

    # ── The markdown-projection ledger ───────────────────────────────────────
    #
    # A BACKLOG, not a scan. The projection could have compared every item against a
    # manifest on every pass, and that shape has a defect the sweep-marker idiom does not:
    # the maintenance host stops re-invoking a batched pass the moment it returns 0, so a
    # cursor-and-scan design would examine one bounded window per TICK and a change to the
    # ten-thousandth item would wait hours behind items that had nothing to say. Keyed on
    # "what disagrees with its ledger row" the query returns rows only when there is real
    # work, returns 0 exactly when the vault is settled, and converges inside one tick.

    #: The two ledger states that take an item OUT of the projection backlog, spelled once
    #: so the batch query and the count cannot disagree about what "waiting" means — the
    #: shape that makes a status number quietly stop matching the work.
    _VAULT_PROJECTABLE = "COALESCE(v.owner_deleted, 0) = 0 AND COALESCE(v.conflict, '') = ''"

    def items_needing_vault_projection(self, limit: int, after_id: str | None = None) -> list[dict]:
        """One bounded batch of items whose markdown projection is out of date.

        An item qualifies when it has no ledger row at all (never projected) or when its
        ``updated_at`` no longer matches the value the last projection was rendered from.
        A row carrying ``owner_deleted`` or a standing ``conflict`` is EXCLUDED regardless of
        either. The tombstone is the whole "a removed file is not silently re-created"
        clause; the conflict exclusion is the "never the loser of an unwitnessed conflict"
        one — a backlog that ignored it would overwrite the very page the sync refused to
        touch, on the very next tick, and call it a projection.

        Keyset cursor on ``items.id``, like :meth:`items_missing_chunks`, so peak memory is
        bounded and an item the renderer declines cannot absorb every sub-batch.
        """
        params: list[object] = []
        cursor = ""
        if after_id:
            cursor = "AND i.id > ? "
            params.append(after_id)
        params.append(int(limit))
        rows = self.db.execute(
            "SELECT i.id AS id, i.updated_at AS updated_at "
            "FROM items i LEFT JOIN vault_projections v ON v.item_id = i.id "
            f"WHERE {self._VAULT_PROJECTABLE} "
            "AND (v.item_id IS NULL OR COALESCE(v.projected_updated_at, '') "
            "     IS NOT COALESCE(i.updated_at, '')) "
            f"{cursor}"
            "ORDER BY i.id ASC LIMIT ?",
            tuple(params),
        ).fetchall()
        return [{"id": r["id"], "updated_at": r["updated_at"] or ""} for r in rows]

    def count_items_needing_vault_projection(self) -> int:
        """How many items are waiting to be projected — the status/probe number."""
        row = self.db.execute(
            "SELECT COUNT(*) AS n FROM items i "
            "LEFT JOIN vault_projections v ON v.item_id = i.id "
            f"WHERE {self._VAULT_PROJECTABLE} "
            "AND (v.item_id IS NULL OR COALESCE(v.projected_updated_at, '') "
            "     IS NOT COALESCE(i.updated_at, ''))"
        ).fetchone()
        return int(row["n"] or 0) if row is not None else 0

    def record_vault_projection(
        self,
        item_id: str,
        *,
        relpath: str,
        updated_at: str,
        body_hash: str,
        projected_at: str,
        seen_mtime: float,
    ) -> None:
        """Record that *item_id* now has a file on disk with exactly these bytes.

        Written AFTER the file lands, never before: a row claiming a projection that failed
        to write would take the item out of the backlog and the page would never appear.
        Clears ``owner_deleted`` and ``conflict`` because writing the page is the resolution
        of both.
        """
        self.db.execute(
            "INSERT INTO vault_projections "
            "(item_id, relpath, projected_updated_at, projected_body_hash, projected_at, "
            " owner_deleted, seen_mtime, conflict) VALUES (?, ?, ?, ?, ?, 0, ?, '') "
            "ON CONFLICT(item_id) DO UPDATE SET relpath = excluded.relpath, "
            "projected_updated_at = excluded.projected_updated_at, "
            "projected_body_hash = excluded.projected_body_hash, "
            "projected_at = excluded.projected_at, seen_mtime = excluded.seen_mtime, "
            "owner_deleted = 0, conflict = ''",
            (item_id, relpath, updated_at, body_hash, projected_at, float(seen_mtime)),
        )
        self.db.commit()

    def record_vault_examination(
        self, item_id: str, *, seen_mtime: float, conflict: str = ""
    ) -> None:
        """Record that the sync LOOKED at *item_id*'s file, and what it concluded.

        Separate from :meth:`record_vault_projection` because the projected bytes did not
        change: this is how a refusal (a two-sided conflict, an unparseable edit, an item
        too large to project) leaves a durable trace instead of being re-discovered and
        re-refused on every sub-batch forever.
        """
        self.db.execute(
            "INSERT INTO vault_projections (item_id, relpath, seen_mtime, conflict) "
            "VALUES (?, '', ?, ?) "
            "ON CONFLICT(item_id) DO UPDATE SET seen_mtime = excluded.seen_mtime, "
            "conflict = excluded.conflict",
            (item_id, float(seen_mtime), conflict),
        )
        self.db.commit()

    def vault_projection_flags(self) -> list[dict]:
        """Every ledger row that is waiting on the OWNER: a conflict or a deleted page.

        The verification surface's input. Ordered so a probe's evidence and a lint's flag
        list are stable across runs rather than in whatever order SQLite felt like.
        """
        rows = self.db.execute(
            "SELECT * FROM vault_projections "
            "WHERE COALESCE(conflict, '') != '' OR COALESCE(owner_deleted, 0) != 0 "
            "ORDER BY item_id ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def vault_projection(self, item_id: str) -> dict | None:
        """One ledger row, or None when the item has never been projected."""
        row = self.db.execute(
            "SELECT * FROM vault_projections WHERE item_id = ?", (item_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def vault_projections(self, *, limit: int = 0, after_item_id: str = "") -> list[dict]:
        """Ledger rows in item-id order, optionally one bounded page at a time.

        The absorb half of the sync walks these, so it needs the same keyset bound the
        projection half has: reading every page of a large vault on every sub-batch would
        make "bounded" true of the writes and false of the work.
        """
        params: list[object] = []
        where = ""
        if after_item_id:
            where = "WHERE item_id > ? "
            params.append(after_item_id)
        tail = ""
        if limit > 0:
            tail = "LIMIT ?"
            params.append(int(limit))
        rows = self.db.execute(
            f"SELECT * FROM vault_projections {where}ORDER BY item_id ASC {tail}",  # noqa: S608
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]

    def vault_tag_membership(self) -> list[dict]:
        """``(tag, item_id, title)`` for every live projected page — the tag hubs' input.

        ONE query rather than a `get_item` per ledger row. The hubs exist so a ``[[tag-x]]``
        link in an item page resolves to something, and building them from N round trips would
        make a cheap navigation aid the most expensive thing in the pass.
        """
        rows = self.db.execute(
            "SELECT t.name AS tag, i.id AS item_id, i.title AS title "
            "FROM vault_projections v "
            "JOIN items i ON i.id = v.item_id "
            "JOIN item_tags it ON it.item_id = v.item_id "
            "JOIN tags t ON t.id = it.tag_id "
            "WHERE COALESCE(v.owner_deleted, 0) = 0 "
            "ORDER BY t.name, i.id"
        ).fetchall()
        return [{"tag": r["tag"], "id": r["item_id"], "title": r["title"] or ""} for r in rows]

    def orphan_vault_projections(self, *, limit: int = 0) -> list[dict]:
        """Ledger rows whose item is GONE — the files a deletion must collect.

        This query is the reason the table carries no foreign key: with `ON DELETE CASCADE`
        the row would vanish with the item and nothing would remember that a file existed,
        so "a removed item leaves no orphan file" would be unenforceable.
        """
        tail = "LIMIT ?" if limit > 0 else ""
        params = (int(limit),) if limit > 0 else ()
        rows = self.db.execute(
            "SELECT v.* FROM vault_projections v LEFT JOIN items i ON i.id = v.item_id "
            f"WHERE i.id IS NULL ORDER BY v.item_id ASC {tail}",  # noqa: S608
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def forget_vault_projection(self, item_id: str) -> None:
        """Drop a ledger row — used once its file has been deleted."""
        self.db.execute("DELETE FROM vault_projections WHERE item_id = ?", (item_id,))
        self.db.commit()

    def rearm_vault_projection(self, *item_ids: str) -> None:
        """Put *item_ids* back in the projection backlog without touching ``updated_at``.

        The backlog is keyed on ``items.updated_at``, which covers a title/content/tag edit
        because `update_item` touches it. It does NOT cover a change that belongs to a JOIN
        TABLE: adding a typed relation or a collection membership changes what the page must
        say while leaving the item row byte-identical, so a projection keyed only on
        `updated_at` would keep serving a page whose ``relations:`` block is stale — for as
        long as nobody happens to edit the item.

        Re-arming rather than bumping `updated_at`: that column means "the USER changed this"
        and powers an honest "Last updated" and the recency tie-break, so writing to it from a
        relation insert would make every graph edge look like an edit the user made. A
        ``owner_deleted`` tombstone is deliberately NOT cleared — the owner deleting a page
        outranks a relation being added to its item.
        """
        for item_id in item_ids:
            if not item_id:
                continue
            self.db.execute(
                "UPDATE vault_projections SET projected_updated_at = '' WHERE item_id = ?",
                (item_id,),
            )
        self.db.commit()

    def mark_vault_page_deleted(self, item_id: str) -> None:
        """Tombstone: the OWNER deleted this page, so the projection must not re-create it."""
        self.db.execute(
            "UPDATE vault_projections SET owner_deleted = 1 WHERE item_id = ?", (item_id,)
        )
        self.db.commit()

    @staticmethod
    def _canonical_edge(a_id: str, b_id: str, a_chunk, b_chunk) -> tuple:
        """One unordered item pair in its single canonical representation.

        ``(min(id), max(id))`` with the chunk-index provenance TRANSPOSED alongside the ids,
        so ``source_chunk_index`` always names a chunk of ``source_item_id``. Swapping the
        ids without swapping their chunk indices is the silent way to make an edge explain
        itself with the wrong section of the wrong document.
        """
        if a_id <= b_id:
            return (a_id, b_id, a_chunk, b_chunk)
        return (b_id, a_id, b_chunk, a_chunk)

    def upsert_similarity_edges(self, rows: list[dict]) -> int:
        """Write similarity edges, canonicalised, MAX-wins on conflict. Returns rows written.

        Each row is ``{source_item_id, target_item_id, score, source_chunk_index,
        target_chunk_index}``; ``claimed_by`` is optional and names the item whose pass
        derived the row (see the ``by_source``/``by_target`` note on the table). Ids are
        canonicalised HERE rather than trusted from the caller, so the (min, max) invariant
        holds for every writer including the related-items endpoint.

        **MAX wins on conflict, matching the roll-up rule one level up.** Cosine is
        symmetric, so two passes over the same pair should agree — but each pass sees only
        the candidates its own ANN query returned, so the narrower view can score the pair
        lower. Keeping the larger score makes the MAX rule hold across passes as well as
        within one, and stops an edge's strength from depending on which item was swept
        last. A losing row still records its claim flag, which is what keeps the edge alive
        when the other writer withdraws.
        """
        written = 0
        now = utc_now_iso()
        for row in rows or []:
            a_id = str(row.get("source_item_id") or "")
            b_id = str(row.get("target_item_id") or "")
            if not a_id or not b_id or a_id == b_id:
                continue  # a self-edge is not a similarity finding
            src, tgt, src_chunk, tgt_chunk = self._canonical_edge(
                a_id, b_id, row.get("source_chunk_index"), row.get("target_chunk_index")
            )
            claimed_by = row.get("claimed_by")
            by_source = 1 if claimed_by == src else 0
            by_target = 1 if claimed_by == tgt else 0
            self.db.execute(
                "INSERT INTO item_similarity_edges "
                "(source_item_id, target_item_id, score, source_chunk_index, "
                " target_chunk_index, by_source, by_target, computed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(source_item_id, target_item_id) DO UPDATE SET "
                # The score and its provenance move together: a score that came from a
                # different chunk pair than the one recorded would make the edge explain
                # itself with evidence that does not support it.
                "  source_chunk_index = CASE WHEN excluded.score > item_similarity_edges.score "
                "    THEN excluded.source_chunk_index ELSE item_similarity_edges.source_chunk_index"
                "    END, "
                "  target_chunk_index = CASE WHEN excluded.score > item_similarity_edges.score "
                "    THEN excluded.target_chunk_index ELSE item_similarity_edges.target_chunk_index"
                "    END, "
                "  score = MAX(excluded.score, item_similarity_edges.score), "
                # Claims accumulate: a second writer must never clear the first writer's
                # flag, or the pair would die the next time that first writer withdrew.
                "  by_source = MAX(excluded.by_source, item_similarity_edges.by_source), "
                "  by_target = MAX(excluded.by_target, item_similarity_edges.by_target), "
                "  computed_at = excluded.computed_at",
                (
                    src,
                    tgt,
                    float(row.get("score") or 0.0),
                    src_chunk,
                    tgt_chunk,
                    by_source,
                    by_target,
                    now,
                ),
            )
            written += 1
        if written:
            self.db.commit()
        return written

    def release_similarity_claims(self, item_id: str, keep: set[tuple[str, str]]) -> int:
        """Withdraw *item_id*'s authorship of every edge it touches except the pairs in
        *keep*, deleting rows no writer claims any more. Returns rows deleted.

        This is the whole answer to "recomputing one item must NOT delete an edge another
        item's pass created". *keep* holds canonical ``(source, target)`` tuples the current
        pass re-derived; every other edge touching *item_id* loses only ITS OWN claim flag.
        The row survives on the other endpoint's flag and is deleted only when both flags
        reach 0 — so an edge B-A that B's pass found outlives any number of recomputes of A,
        in either id ordering, and a stale edge nobody vouches for is still reclaimed.
        """
        rows = self.db.execute(
            "SELECT source_item_id, target_item_id, by_source, by_target "
            "FROM item_similarity_edges WHERE source_item_id = ? OR target_item_id = ?",
            (item_id, item_id),
        ).fetchall()
        deleted = 0
        for r in rows:
            src, tgt = r["source_item_id"], r["target_item_id"]
            if (src, tgt) in keep:
                continue
            mine = "by_source" if src == item_id else "by_target"
            theirs = "by_target" if src == item_id else "by_source"
            if not r[mine]:
                continue  # never claimed this pair; not ours to withdraw
            if r[theirs]:
                self.db.execute(
                    f"UPDATE item_similarity_edges SET {mine} = 0 "  # noqa: S608 — fixed literal
                    "WHERE source_item_id = ? AND target_item_id = ?",
                    (src, tgt),
                )
                continue
            self.db.execute(
                "DELETE FROM item_similarity_edges "
                "WHERE source_item_id = ? AND target_item_id = ?",
                (src, tgt),
            )
            deleted += 1
        self.db.commit()
        return deleted

    def similarity_degree(self, item_id: str) -> int:
        """How many similarity edges TOUCH *item_id*, inbound and outbound.

        Degree counts both legs because the canonical (min, max) ordering makes which leg an
        edge lands on an accident of id sort order, not a direction. A one-legged count
        would let a popular item accumulate unbounded edges on its other leg.
        """
        row = self.db.execute(
            "SELECT COUNT(*) AS n FROM item_similarity_edges "
            "WHERE source_item_id = ? OR target_item_id = ?",
            (item_id, item_id),
        ).fetchone()
        return int(row["n"]) if row else 0

    def enforce_similarity_degree_cap(self, item_ids, cap: int) -> int:
        """Evict the lowest-scoring edges until every id in *item_ids* has degree <= *cap*.
        Returns rows deleted.

        🔴 This is a GLOBAL cap, not the pass's per-item top-K truncation, and the two are
        not interchangeable. Top-K bounds how many edges ONE item's pass writes; it says
        nothing about 500 other items each writing one edge that happens to point at the
        same popular document. The cap is therefore applied to every item a write touched —
        the swept item AND each of its neighbours — which is what makes inbound accumulation
        bounded no matter how many passes converge on one item.

        Eviction is by lowest score first, with ``rowid`` breaking ties so the outcome is
        deterministic rather than dependent on SQLite's scan order.
        """
        limit = max(0, int(cap))
        deleted = 0
        for item_id in dict.fromkeys(item_ids):  # de-duplicate, preserve order
            if not item_id:
                continue
            excess = self.similarity_degree(item_id) - limit
            if excess <= 0:
                continue
            victims = self.db.execute(
                "SELECT source_item_id, target_item_id FROM item_similarity_edges "
                "WHERE source_item_id = ? OR target_item_id = ? "
                "ORDER BY score ASC, rowid ASC LIMIT ?",
                (item_id, item_id, excess),
            ).fetchall()
            for v in victims:
                self.db.execute(
                    "DELETE FROM item_similarity_edges "
                    "WHERE source_item_id = ? AND target_item_id = ?",
                    (v["source_item_id"], v["target_item_id"]),
                )
                deleted += 1
        if deleted:
            self.db.commit()
        return deleted

    def similar_items(self, item_id: str, *, limit: int, min_score: float) -> list[dict]:
        """*item_id*'s similar neighbours above *min_score*, best first.

        Reads BOTH legs and normalises each row to the caller's point of view: ``item_id``
        is the neighbour's id and ``chunk_index``/``neighbour_chunk_index`` are oriented so
        the first always names a chunk of the item asked about. Canonical (min, max) storage
        means the queried item is sometimes the stored source and sometimes the stored
        target, and a reader that forgets that silently returns half its neighbours.

        The threshold is a real one applied in SQL, which is the point of the table: the
        related-items surface it replaces ranked by an unthresholded shared-entity COUNT, so
        two documents that merely both mentioned a common word scored as "related".
        """
        rows = self.db.execute(
            "SELECT source_item_id, target_item_id, score, source_chunk_index, "
            "       target_chunk_index "
            "FROM item_similarity_edges "
            "WHERE (source_item_id = ? OR target_item_id = ?) AND score >= ? "
            "ORDER BY score DESC, source_item_id ASC, target_item_id ASC LIMIT ?",
            (item_id, item_id, float(min_score), max(0, int(limit))),
        ).fetchall()
        out: list[dict] = []
        for r in rows:
            mine_is_source = r["source_item_id"] == item_id
            out.append(
                {
                    "item_id": r["target_item_id"] if mine_is_source else r["source_item_id"],
                    "score": float(r["score"]),
                    "chunk_index": (
                        r["source_chunk_index"] if mine_is_source else r["target_chunk_index"]
                    ),
                    "neighbour_chunk_index": (
                        r["target_chunk_index"] if mine_is_source else r["source_chunk_index"]
                    ),
                }
            )
        return out

    def count_similarity_edges(self) -> int:
        """Total materialised similarity edges. One row per unordered pair, so this is the
        edge count of the graph and not double it."""
        row = self.db.execute("SELECT COUNT(*) AS n FROM item_similarity_edges").fetchone()
        return int(row["n"]) if row else 0

    def chunk_vectors_by_ids(self, chunk_ids) -> list[dict]:
        """``{id, item_id, chunk_index, embedding, embedding_model_id, embedding_provider}`` for
        the given chunk ids, embeddings decoded, unembedded rows dropped. The model that wrote
        each vector rides along, so a comparison can keep to one model's.

        Serves the ANN arm: ``candidate_chunk_ids`` returns ids, and scoring needs the
        vector plus which item and which chunk position it belongs to. Ids are inlined as
        placeholders (never interpolated values) and the list is bounded by the caller's k.
        """
        ids = [c for c in dict.fromkeys(chunk_ids) if c]
        if not ids:
            return []
        from personalclaw.knowledge.embedder import bytes_to_floats

        marks = ",".join("?" * len(ids))
        rows = self.db.execute(
            "SELECT id, item_id, chunk_index, embedding, embedding_model_id, "  # noqa: S608
            f"embedding_provider FROM chunks WHERE id IN ({marks}) AND embedding IS NOT NULL",
            tuple(ids),
        ).fetchall()
        out = []
        for r in rows:
            vec = bytes_to_floats(r["embedding"]) if r["embedding"] else []
            if vec:
                out.append(
                    {
                        "id": r["id"],
                        "item_id": r["item_id"],
                        "chunk_index": r["chunk_index"],
                        "embedding": vec,
                        "embedding_model_id": r["embedding_model_id"],
                        "embedding_provider": r["embedding_provider"],
                    }
                )
        return out

    def iter_embedded_chunks(self, exclude_item_id: str | None = None):
        """Stream ``{item_id, chunk_index, embedding, embedding_model_id, embedding_provider}`` for
        every embedded chunk, optionally skipping one item's own chunks.

        The exact-scan fallback for when the ANN index cannot serve a query. STREAMED rather
        than ``fetchall``-ed, exactly as the retrieval vector arm does, so peak memory stays
        O(1) rows instead of O(corpus) on a library of any size.
        """
        from personalclaw.knowledge.embedder import bytes_to_floats

        sql = (
            "SELECT item_id, chunk_index, embedding, embedding_model_id, embedding_provider "
            "FROM chunks WHERE embedding IS NOT NULL"
        )
        params: tuple = ()
        if exclude_item_id:
            sql += " AND item_id != ?"
            params = (exclude_item_id,)
        for r in self.db.execute(sql, params):
            vec = bytes_to_floats(r["embedding"]) if r["embedding"] else []
            if vec:
                yield {
                    "item_id": r["item_id"],
                    "chunk_index": r["chunk_index"],
                    "embedding": vec,
                    "embedding_model_id": r["embedding_model_id"],
                    "embedding_provider": r["embedding_provider"],
                }

    def count_items_with_embedded_chunks(self) -> int:
        """How many items have at least one embedded chunk.

        The similarity pass's PRECONDITION check: with fewer than two such items there is no
        pair to score, and sweeping anyway would mint sweep rows the pass can never revisit
        (a sweep is once-per-item), permanently stranding the library's first documents with
        no edges. Same shape as ``link_backfill._has_entities``.
        """
        row = self.db.execute(
            "SELECT COUNT(DISTINCT item_id) AS n FROM chunks WHERE embedding IS NOT NULL"
        ).fetchone()
        return int(row["n"]) if row else 0

    def reembed_all(
        self,
        embedder,
        on_progress=None,
        *,
        only_missing: bool = False,
        limit: int | None = None,
    ) -> dict:
        """Re-embed every active knowledge item with ``embedder`` (which exposes
        ``embed_for_item(title, summary)``, matching the ingestion pipeline).

        *only_missing* narrows the scope to items with NO vector, and *limit* bounds one
        invocation. Together they make this the bounded, RESUMABLE drainer the derived
        refresh needs: a restructure NULLs the affected items' vectors (a split's halves must
        not keep the parent's), and the maintenance pass then drains that backlog a batch at a
        time. Deliberately the same method rather than a second embedder — one WHERE clause,
        so the vectors a refresh writes are identical to the ones a full re-index writes, and
        there is no chance of two loops drifting on grouping, retry or text composition.

        Embeds in GROUPS through ``knowledge.embed_batch.embed_texts`` — one provider
        call per group instead of one per item, with bounded retry and adaptive bisection. On
        a whole-library re-index that is the difference between a rate-limit blip costing a
        retry and it costing an item its vector for good. The item text is composed here with
        the pipeline's own ``compose_item_text``, which is exactly what ``embed_for_item``
        does internally, so the vectors are identical to the per-item path this replaces.

        ``on_progress(done, total)`` still fires once per item, in order, for job-progress
        streaming — grouping makes it coarser in TIME, not in call count. Items whose
        embedding fails are left vector-less and fall back to keyword/FTS retrieval; they are
        never corrupted and never deleted. An item the model refused for its size is remembered
        (``embed_refusals``), and *only_missing* passes over it until its text or the model
        changes, rather than sending it again on every pass. Returns counts.
        """
        # The same "text-bearing" test `count_items_missing_embedding` uses, so the backlog a
        # pass drains is exactly the backlog the counters report. Without it a genuinely empty
        # item would be selected every batch, fail to embed, and hold the pass open forever.
        fp = active_fingerprint()
        stamp = fp.params if fp is not None else (None, None)
        sql = "SELECT id, title, summary, content, updated_at FROM items WHERE status = 'active'"
        params: tuple[Any, ...] = ()
        held = 0
        if only_missing:
            sql += " AND embedding IS NULL AND (COALESCE(title,'') != '' OR COALESCE(content,'') != '')"  # noqa: E501
            # Not one the model refused for its size, as it stands now and for this model.
            refused_now = (
                "EXISTS (SELECT 1 FROM embed_refusals r WHERE r.item_id = items.id "
                "AND r.model_id IS ? AND r.provider IS ? AND r.item_updated_at = items.updated_at)"
            )
            sql += f" AND NOT {refused_now}"
            params = tuple(stamp)
            held = int(
                self.db.execute(
                    f"SELECT COUNT(*) FROM items WHERE status = 'active' AND embedding IS NULL "
                    f"AND {refused_now}",
                    tuple(stamp),
                ).fetchone()[0]
            )
        sql += " ORDER BY id"
        if limit is not None:
            sql += " LIMIT ?"
            params = (*params, max(1, int(limit)))
        rows = self.db.execute(sql, params).fetchall()
        total = len(rows)
        done = reembedded = failed = refused = 0
        embedded_ids: list[str] = []
        from personalclaw.knowledge.embed_batch import batch_size_from_config, embed_texts
        from personalclaw.knowledge.embedder import compose_item_text, floats_to_bytes
        from personalclaw.knowledge.pipeline.runner import active_batch_embed_fn

        embed_many = active_batch_embed_fn(embedder)
        embed_one = self._item_embed_one(embedder)
        size = batch_size_from_config()

        for start in range(0, total, size):
            group = rows[start : start + size]
            texts = []
            for r in group:
                title = r["title"] or ""
                summary = r["summary"] if "summary" in r.keys() else None
                content = r["content"] if "content" in r.keys() else None
                # Fall back to a content prefix when there's no title (chunk items).
                text_title = title or (content or "")[:200]
                texts.append(compose_item_text(text_title, summary, content))
            # A blank composed text never reaches a provider: ``UnifiedEmbedder.embed``
            # refuses one today, and a batch call cannot refuse a single member without
            # refusing its whole group. Such an item counts as failed, exactly as before.
            embeddable = [i for i, t in enumerate(texts) if t.strip()]
            vectors: list[list[float] | None] = [None] * len(texts)
            too_long: set[int] = set()
            if embeddable:
                # `size` matches the slice, so this is one group per call — the outer loop
                # owns the grouping precisely so progress streams while it runs.
                said_no: set[int] = set()
                got = embed_texts(
                    [texts[i] for i in embeddable],
                    embed_many=embed_many,
                    embed_one=embed_one,
                    batch_size=size,
                    refused=said_no,
                )
                for i, vec in zip(embeddable, got):
                    vectors[i] = vec
                too_long = {embeddable[i] for i in said_no}
            for index in sorted(too_long):
                if stamp[0] is None:
                    continue  # no model to remember the refusal against
                r = group[index]
                self.db.execute(
                    "INSERT OR REPLACE INTO embed_refusals "
                    "(item_id, model_id, provider, item_updated_at, refused_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (r["id"], *stamp, r["updated_at"], utc_now_iso()),
                )
                refused += 1
            for r, vec in zip(group, vectors):
                if vec:
                    # With the model that wrote it, in the same statement (the rule for a
                    # chunk), so a re-index re-embeds only what the model bound now has not.
                    self.db.execute(
                        "UPDATE items SET embedding = ?, embedding_model_id = ?, "
                        "embedding_provider = ? WHERE id = ?",
                        (floats_to_bytes(vec), *stamp, r["id"]),
                    )
                    reembedded += 1
                    embedded_ids.append(r["id"])
                else:
                    failed += 1
                done += 1
                if on_progress is not None:
                    on_progress(done, total)
        self.db.commit()
        # An item this gave its first vector no longer "has no embeddings".
        self.retire_embedding_verdicts(embedded_ids)
        # `refused`: failed items the model refused for their size this time, among `failed`;
        # `held`: items it refused before, passed over (`embed_refusals`), not among `total`.
        return {
            "reembedded": reembedded,
            "failed": failed,
            "total": total,
            "refused": refused,
            "held": held,
        }

    # -- Chunk-vector fingerprinting ---------------------------------------------

    def count_stale_chunk_vectors(self) -> int:
        """Chunk vectors written by a model other than the one bound now. 0 if none bound.

        ``clear_stale_embeddings`` + ``reembed_all`` rewrite the ITEM vectors on a model switch
        and never touch ``chunks``, and the chunk backfill only visits items with NO chunk rows —
        so before this method there was no counter, and no code path, that could see a
        library whose whole passage layer came from the previous model.
        """
        fp = active_fingerprint()
        if fp is None:
            return 0
        return count_stale_chunks(self.db, fp)

    def stale_vector_item_rows(self, *, include_archived: bool = False) -> list:
        """Attention rows for the items holding a stale vector — a passage's, or the
        whole-item one — which search skips. ``[]`` with no model bound, where nothing is
        compared at all."""
        fp = active_fingerprint()
        if fp is None:
            return []
        from .embedding_fingerprint import stale_rows, stale_vector_items

        return stale_rows(stale_vector_items(self.db, fp, include_archived=include_archived))

    def reembed_stale_chunks(
        self,
        embedder,
        on_progress=None,
        *,
        limit: int | None = None,
    ) -> dict:
        """Re-embed every chunk whose vector came from a different embedding model.

        The counterpart ``reembed_all`` never had: it rewrites the PASSAGE layer, in place,
        and re-stamps each row with the active fingerprint. Returns the counts, and
        ``stale_remaining`` READ BACK FROM THE ROWS after the pass rather than inferred from
        "we processed everything" — a provider that failed on three chunks leaves three rows
        on the old model, and a re-index that reported done on that state would be exactly
        the write-that-reported-success-and-did-not-land failure the fingerprint exists to remove.

        Chunk ids are preserved (an UPDATE, not a delete+insert), so citations and any other
        reference to a chunk id survive a re-index. Each item is written as soon as every one
        of its passages in the pass has been embedded (:meth:`_write_reembedded_chunks`): the
        ANN index and the bound external store first, its rows last. A pass that stops
        anywhere — the gateway stopped, the machine off — leaves the rows it re-stamped with
        both copies already holding their new vectors, and the rest still stale, which the next
        pass re-embeds.
        """
        fp = active_fingerprint()
        if fp is None:
            # Nothing is bound, so "stale" is undefined and re-embedding is impossible.
            return {
                "reembedded": 0,
                "failed": 0,
                "total": 0,
                "stale_remaining": 0,
                "fingerprint": None,
            }

        sql = (
            "SELECT c.id, c.item_id, c.text FROM chunks c "
            f"WHERE c.embedding IS NOT NULL AND {STALE_PREDICATE} "  # noqa: S608 — literal
            "ORDER BY c.item_id, c.chunk_index"
        )
        params: tuple[Any, ...] = fp.params
        if limit is not None:
            sql += " LIMIT ?"
            params = (*fp.params, max(1, int(limit)))
        rows = self.db.execute(sql, params).fetchall()
        total = len(rows)
        done = reembedded = failed = 0

        from personalclaw.knowledge.embed_batch import batch_size_from_config, embed_texts
        from personalclaw.knowledge.embedder import floats_to_bytes
        from personalclaw.knowledge.pipeline.runner import active_batch_embed_fn

        embed_many = active_batch_embed_fn(embedder)
        embed_one = getattr(embedder, "embed", None)
        if not callable(embed_one):
            # Same graceful skip as ``embed_item_chunks``: an embedder with no ``embed`` (a
            # minimal stub) cannot produce a vector, and pretending otherwise would blank
            # every stale chunk's vector rather than leave it recoverable.
            return {
                "reembedded": 0,
                "failed": total,
                "total": total,
                "stale_remaining": count_stale_chunks(self.db, fp),
                "fingerprint": str(fp),
            }
        size = batch_size_from_config()
        # An item's new vectors wait here until every one of its passages in the pass has been
        # embedded, so each item is written once, whole. The rows are in item order, so only the
        # item the next group goes on with can still be waiting for more.
        waiting: dict[str, dict[str, bytes]] = {}

        for start in range(0, total, size):
            group = rows[start : start + size]
            texts = [(r["text"] or "") for r in group]
            embeddable = [i for i, t in enumerate(texts) if t.strip()]
            vectors: list[list[float] | None] = [None] * len(texts)
            if embeddable:
                got = embed_texts(
                    [texts[i] for i in embeddable],
                    embed_many=embed_many,
                    embed_one=embed_one,
                    batch_size=size,
                )
                for i, vec in zip(embeddable, got):
                    vectors[i] = vec
            for r, vec in zip(group, vectors):
                if vec:
                    waiting.setdefault(str(r["item_id"]), {})[r["id"]] = floats_to_bytes(vec)
                else:
                    failed += 1
                done += 1
                if on_progress is not None:
                    on_progress(done, total)
            goes_on = str(rows[start + size]["item_id"]) if start + size < total else None
            for item_id in [i for i in waiting if i != goes_on]:
                reembedded += self._write_reembedded_chunks(item_id, waiting.pop(item_id), fp)

        return {
            "reembedded": reembedded,
            "failed": failed,
            "total": total,
            "stale_remaining": count_stale_chunks(self.db, fp),
            "fingerprint": str(fp),
        }

    def _write_reembedded_chunks(
        self, item_id: str, vectors: dict[str, bytes], fp: EmbeddingFingerprint
    ) -> int:
        """Write one item's re-embedded passage vectors (``{chunk id: vector}``), made by *fp*.

        The copies first, the rows last. The ANN index and the bound external store are each
        given the item's passages as they are about to be — these vectors, the rest as they are
        — and only then do the rows take the vectors, each with the model's name in the same
        statement. The row is what says a vector can be compared (the freshness join reads the
        row), and the chunk ids do not change, so a copy written after its rows could be left
        holding the previous model's vector under an id whose row says the new model: the index's
        row-count reconciliation cannot see that, and an external store's hits, scored against
        the previous model's vectors, would be taken as the new model's. A stop between the two
        instead leaves rows that still read stale, with their old vectors, which the next pass
        re-embeds and writes again. Returns the rows written.
        """
        live = [
            tuple(r)
            for r in self.db.execute(
                f"SELECT {_EXTERNAL_ROW_COLUMNS} FROM chunks "  # noqa: S608 — literal constant
                "WHERE item_id = ? ORDER BY chunk_index",
                (item_id,),
            ).fetchall()
        ]
        about_to_be = [
            (*r[:4], vectors[r[0]], *r[5:8], fp.model_id, fp.provider) if r[0] in vectors else r
            for r in live
        ]
        self.vec_index.sync_item(item_id, [(r[0], r[4]) for r in about_to_be])
        _external_replace_item(item_id, about_to_be)
        written = [(vectors[r[0]], fp.model_id, fp.provider, r[0]) for r in live if r[0] in vectors]
        self.db.executemany(
            "UPDATE chunks SET embedding = ?, embedding_model_id = ?, embedding_provider = ? "
            "WHERE id = ?",
            written,
        )
        return len(written)

    def reindex_external_vector_store(self, *, force: bool = False) -> dict:
        """Push the WHOLE corpus's chunk vectors into the bound external store (#3139).

        The corpus-level counterpart the per-item write-through never had. Binding a provider
        over an already-populated library left the external store empty, and an
        empty-but-REACHABLE store is a healthy store — so the fail-soft WARNING never fired and
        the chunk arm simply answered nothing. The only repair available was re-chunking each
        item by hand, one at a time.

        Per item, through the same delete-then-upsert the per-item route uses, so a re-run is
        idempotent and a partial previous generation is replaced rather than merged into.

        Skips the walk when the store already holds the right number of vectors — the whole
        corpus is re-upserted on every binding otherwise, and binding happens on every gateway
        boot for an enabled app. ``describe().count`` is the backend's own answer; a backend
        that cannot report one (``None``) or that is unreachable is always walked, because
        "cannot tell" must not read as "in sync". *force* walks unconditionally.

        Returns the counts. Not bound is a no-op reporting ``bound: False``.
        """
        provider = _external_vector_store()
        local_chunks = int(
            self.db.execute("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL").fetchone()[0]
        )
        if provider is None:
            return {
                "bound": False,
                "skipped": False,
                "items": 0,
                "chunks": 0,
                "local_chunks": local_chunks,
                "external_count": None,
            }

        external_count: int | None = None
        try:
            # By contract `describe()` must not raise; an app that breaks the contract must
            # not break the backfill, so the cheap path degrades to the full walk.
            external_count = provider.describe().count
        except Exception:  # noqa: BLE001 - a diagnostics read must never fail a bind
            logger.debug("external vector store: describe() failed during backfill", exc_info=True)
        if not force and external_count is not None and external_count == local_chunks:
            return {
                "bound": True,
                "skipped": True,
                "items": 0,
                "chunks": 0,
                "local_chunks": local_chunks,
                "external_count": external_count,
            }

        item_ids = [
            str(r[0])
            for r in self.db.execute(
                "SELECT DISTINCT item_id FROM chunks WHERE embedding IS NOT NULL ORDER BY item_id"
            ).fetchall()
        ]
        written = 0
        for item_id in item_ids:
            rows = self.db.execute(
                f"SELECT {_EXTERNAL_ROW_COLUMNS} FROM chunks "  # noqa: S608 — literal constant
                "WHERE item_id = ? ORDER BY chunk_index",
                (item_id,),
            ).fetchall()
            _external_replace_item(item_id, rows)
            written += sum(1 for r in rows if r["embedding"])
        return {
            "bound": True,
            "skipped": False,
            "items": len(item_ids),
            "chunks": written,
            "local_chunks": local_chunks,
            "external_count": external_count,
        }

    def search_items_fts(self, query, limit=10, offset=0) -> list:
        safe = self._sanitize_fts5(query)
        if not safe:
            return []
        try:
            rows = self.db.execute(
                "SELECT i.*, fts.rank FROM items_fts fts "
                "JOIN items i ON i.rowid = fts.rowid "
                "WHERE items_fts MATCH ? ORDER BY fts.rank LIMIT ? OFFSET ?",
                (safe, limit, offset),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        return self._serialize_items(rows)

    def search_items_fts_count(self, query) -> int:
        safe = self._sanitize_fts5(query)
        if not safe:
            return 0
        try:
            row = self.db.execute(
                "SELECT COUNT(*) FROM items_fts WHERE items_fts MATCH ?", (safe,)
            ).fetchone()
            return row[0] if row else 0
        except sqlite3.OperationalError:
            return 0

    @staticmethod
    def _sanitize_fts5(query: str) -> str:
        tokens = query.split()
        return " ".join('"' + t.replace('"', '""') + '"' for t in tokens if t)

    def add_entity(self, name, entity_type, description=None, aliases=None) -> str:
        eid = str(uuid4())
        now = utc_now_iso()
        self.db.execute(
            "INSERT INTO entities (id, name, entity_type, description, aliases, created_at, updated_at) "  # noqa: E501
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                eid,
                name,
                entity_type,
                description,
                json.dumps(_clean_alias_surfaces(aliases, name=name)),
                now,
                now,
            ),
        )
        self.graph.add_node(eid, name=name, entity_type=entity_type)
        self.db.commit()
        return eid

    def backfill_entity_description(self, entity_id: str, description: str | None) -> bool:
        """Set an entity's description only when it currently has none — so a later,
        richer mention can fill in an entity first extracted without one, without
        clobbering an existing description. Returns True if it wrote."""
        desc = (description or "").strip()
        if not desc:
            return False
        row = self.db.execute(
            "SELECT description FROM entities WHERE id = ?", (entity_id,)
        ).fetchone()
        if row is None or (row["description"] or "").strip():
            return False
        self.db.execute(
            "UPDATE entities SET description = ?, updated_at = ? WHERE id = ?",
            (desc, utc_now_iso(), entity_id),
        )
        self.db.commit()
        return True

    def merge_entity_aliases(self, entity_id: str, aliases) -> int:
        """Union *aliases* into an entity's existing surface set. Returns how many are new.

        The counterpart of `backfill_entity_description` for the alias column, and needed for
        the same reason: after the first ingest an entity ALREADY EXISTS, so a writer that only
        sets aliases at creation time can never learn the spelling a later document introduces.
        Unlike a description, alias sets compose — a second surface does not compete with the
        first — so this unions rather than filling only-when-empty.

        Never removes: an alias the user or an earlier document established is not the current
        document's to retract. Removal is an editing operation and belongs to an editing
        surface, which the knowledge store deliberately does not have for entities.
        """
        row = self.db.execute(
            "SELECT name, aliases FROM entities WHERE id = ?", (entity_id,)
        ).fetchone()
        if row is None:
            return 0
        try:
            current = json.loads(row["aliases"] or "[]")
        except (TypeError, ValueError):
            current = []
        if not isinstance(current, list):
            current = []
        current = [str(a) for a in current if str(a or "").strip()]
        merged = _clean_alias_surfaces(aliases, name=row["name"] or "", existing=current)
        # `_clean_alias_surfaces` only ever APPENDS to *existing* and then applies the cap, so
        # a merged set no longer than the current one means nothing new got in — and writing it
        # would be the one way this method could shrink an already-full set, which its contract
        # forbids. Both cases are the same no-op.
        if len(merged) <= len(current):
            return 0
        self.db.execute(
            "UPDATE entities SET aliases = ?, updated_at = ? WHERE id = ?",
            (json.dumps(merged), utc_now_iso(), entity_id),
        )
        self.db.commit()
        return len(merged) - len(current)

    def find_entity(self, name):
        row = self.db.execute("SELECT * FROM entities WHERE name = ?", (name,)).fetchone()
        if row:
            return dict(row)
        row = self.db.execute(
            "SELECT * FROM entities WHERE LOWER(name) = LOWER(?)", (name,)
        ).fetchone()
        if row:
            return dict(row)
        for row in self.db.execute("SELECT * FROM entities"):
            aliases = json.loads(row["aliases"]) if row["aliases"] else []
            if any(a.lower() == name.lower() for a in aliases):
                return dict(row)
        return None

    def merge_entities(self, keep_id, merge_id):
        self.db.execute(
            "UPDATE entity_relations SET source_id = ? WHERE source_id = ?", (keep_id, merge_id)
        )
        self.db.execute(
            "UPDATE entity_relations SET target_id = ? WHERE target_id = ?", (keep_id, merge_id)
        )
        # Remove self-loops created by the merge
        self.db.execute(
            "DELETE FROM entity_relations WHERE source_id = ? AND target_id = ?", (keep_id, keep_id)
        )
        # Delete mentions that would conflict, then update the rest
        self.db.execute(
            "DELETE FROM mentions WHERE entity_id = ? AND item_id IN (SELECT item_id FROM mentions WHERE entity_id = ?)",  # noqa: E501
            (merge_id, keep_id),
        )
        self.db.execute(
            "UPDATE mentions SET entity_id = ? WHERE entity_id = ?", (keep_id, merge_id)
        )
        self.db.execute("DELETE FROM entities WHERE id = ?", (merge_id,))
        self.db.commit()
        self._load_graph()

    def add_entity_relation(
        self, source_id, target_id, relation_type, description=None, weight=1.0, source_item_id=None
    ) -> str:
        # Idempotent on (source, target, type): the LLM often states the same relation
        # more than once in a single document, and a re-ingest re-extracts it — without
        # this guard each pass appended a duplicate edge, bloating the entity graph.
        existing = self.db.execute(
            "SELECT id FROM entity_relations WHERE source_id = ? AND target_id = ? AND relation_type = ? LIMIT 1",  # noqa: E501
            (source_id, target_id, relation_type),
        ).fetchone()
        if existing:
            self.graph.add_edge(
                source_id, target_id, id=existing["id"], relation_type=relation_type, weight=weight
            )
            return existing["id"]
        rid = str(uuid4())
        now = utc_now_iso()
        self.db.execute(
            "INSERT INTO entity_relations (id, source_id, target_id, relation_type, description, weight, source_item_id, created_at) "  # noqa: E501
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (rid, source_id, target_id, relation_type, description, weight, source_item_id, now),
        )
        self.graph.add_edge(
            source_id, target_id, id=rid, relation_type=relation_type, weight=weight
        )
        self.db.commit()
        return rid

    def add_mention(self, item_id, entity_id, context=None):
        now = utc_now_iso()
        self.db.execute(
            "INSERT OR IGNORE INTO mentions (item_id, entity_id, context, created_at) VALUES (?, ?, ?, ?)",  # noqa: E501
            (item_id, entity_id, context, now),
        )
        self.db.commit()

    def get_neighbors(self, entity_id, depth=1) -> list:
        visited = set()
        frontier = {entity_id}
        for _ in range(depth):
            next_frontier = set()
            for nid in frontier:
                for neighbor in self.graph.successors(nid):
                    if neighbor not in visited and neighbor != entity_id:
                        next_frontier.add(neighbor)
                for neighbor in self.graph.predecessors(nid):
                    if neighbor not in visited and neighbor != entity_id:
                        next_frontier.add(neighbor)
            visited |= frontier
            frontier = next_frontier
        visited |= frontier
        visited.discard(entity_id)
        result = []
        for nid in visited:
            data = self.graph.nodes.get(nid, {})
            result.append(
                {"id": nid, "name": data.get("name"), "entity_type": data.get("entity_type")}
            )
        return result

    def get_entity_subgraph(self, entity_id, depth=2) -> dict:
        visited = set()
        frontier = {entity_id}
        for _ in range(depth):
            next_frontier = set()
            for nid in frontier:
                for neighbor in self.graph.successors(nid):
                    next_frontier.add(neighbor)
                for neighbor in self.graph.predecessors(nid):
                    next_frontier.add(neighbor)
            visited |= frontier
            frontier = next_frontier - visited
        visited |= frontier
        nodes = []
        for nid in visited:
            data = self.graph.nodes.get(nid, {})
            nodes.append({"id": nid, "name": data.get("name"), "type": data.get("entity_type")})
        edges = []
        for u, v, data in self.graph.edges(data=True):
            if u in visited and v in visited:
                edges.append(
                    {
                        "source": u,
                        "target": v,
                        "type": data.get("relation_type"),
                        "weight": data.get("weight"),
                    }
                )
        return {"nodes": nodes, "edges": edges}

    def get_stats(self) -> dict:
        """Library rollups: how much the user HAS. Mirrors are excluded from ``items``.

        Every consumer of this count means the user's own library — the Knowledge header's
        "N items" chip beside the list, Discover's "has this person engaged with Knowledge?"
        signal, and the status readout. A mirrored artifact is none of those: it is
        indexed for search and deliberately never listed, so counting it made the header read
        "3 items" above an empty list on a home whose only content was three artifacts
        (measured on a running gateway) and would have marked Knowledge "engaged" for someone
        who never opened it.

        What a source brought in is left out the same way unless it is a followed feed's or web
        page's or its source says to list it: it is found by search, not listed.
        ``indexed_items`` counts those apart (`listing.library_counts`).
        """
        from personalclaw.knowledge.artifact_ingest import ARTIFACT_ITEM_TYPE

        return {
            **listing.library_counts(self.db, ARTIFACT_ITEM_TYPE),
            "entities": self.db.execute("SELECT COUNT(*) FROM entities").fetchone()[0],
            "relations": self.db.execute("SELECT COUNT(*) FROM entity_relations").fetchone()[0],
        }

    def corpus_overview(self, *, top_tags: int = 15) -> dict:
        """Corpus shape for gap-detection: total non-archived items, a by-type
        breakdown, and the most-common tags. Archived items are excluded so the view
        reflects the active library."""
        # Active + non-archived only — the same scope all_tags() and retrieval use, so
        # the agent's gap-detection view matches what the rest of the system considers
        # the live library (never counts inactive rows).
        active = "status='active' AND COALESCE(is_archived,0)=0"
        total = self.db.execute(
            f"SELECT COUNT(*) FROM items WHERE {active}",  # noqa: S608
        ).fetchone()[0]
        by_type = {
            r["item_type"]: r["c"]
            for r in self.db.execute(
                f"SELECT item_type, COUNT(*) c FROM items WHERE {active} "  # noqa: S608
                "GROUP BY item_type ORDER BY c DESC",
            )
        }
        # Counted from the join, not a denormalized tags.usage_count: the count must
        # respect the SAME active + non-archived scope as everything else here, and a
        # stored counter cannot express that (archiving an item would have to decrement
        # every one of its tags). Tests pin the archived-exclusion behavior.
        tag_rows = self.db.execute(
            "SELECT t.name AS tag, COUNT(*) c FROM item_tags it "
            "JOIN tags t ON t.id = it.tag_id JOIN items i ON i.id = it.item_id "
            f"WHERE i.{active} "  # noqa: S608
            "GROUP BY t.name ORDER BY c DESC, tag LIMIT ?",
            (top_tags,),
        ).fetchall()
        return {
            "total": total,
            "by_type": by_type,
            "top_tags": [{"tag": r["tag"], "count": r["c"]} for r in tag_rows],
            "entities": self.db.execute("SELECT COUNT(*) FROM entities").fetchone()[0],
        }

    def all_tags(self) -> list[str]:
        """Distinct tags across non-archived items, ordered by frequency then name.
        Powers tag autocomplete in the create/edit forms (consistent tag reuse)."""
        rows = self.db.execute(
            "SELECT t.name AS tag FROM item_tags it "
            "JOIN tags t ON t.id = it.tag_id JOIN items i ON i.id = it.item_id "
            "WHERE COALESCE(i.is_archived,0)=0 AND i.status='active' "
            "GROUP BY t.name ORDER BY COUNT(*) DESC, t.name"
        ).fetchall()
        return [r["tag"] for r in rows if r["tag"]]

    # ── Tag taxonomy ─────────────────────────────────────────────────────────

    def list_tags(self) -> list[dict]:
        """Every tag with its parent and live usage count, name-ordered.

        The count is computed from the join and scoped to the live library (active,
        non-archived) so it agrees with `all_tags` and `corpus_overview`. A tag with zero
        members is still listed: an empty tag is a real part of the taxonomy the user
        built, and hiding it would make a parent vanish the moment its last item was
        archived.

        ``listed_count`` leaves out the files an indexed source brought in, as the Library's tag
        filter does (`listing.tag_counts_sql`), so a link to the tag can say what it opens;
        renaming, merging or deleting it still touches ``usage_count``.
        """
        rows = self.db.execute(
            "SELECT t.id, t.name, t.parent_id, p.name AS parent_name, "
            f"{listing.tag_counts_sql()} "
            "FROM tags t LEFT JOIN tags p ON p.id = t.parent_id "
            "ORDER BY t.name"
        ).fetchall()
        return [dict(r) for r in rows]

    def rename_tag(self, tag_id: int, name: str) -> bool:
        """Rename a tag in place. One row — which is exactly why `tags` has a surrogate
        id rather than using `name` as the primary key.

        Refuses a collision instead of silently merging: two tags becoming one is a
        distinct, lossier operation with its own method (:meth:`merge_tags`), and a
        rename that quietly merged would be impossible to undo.
        """
        name = (name or "").strip()
        if not name:
            raise ValueError("tag name is required")
        row = self.db.execute("SELECT id FROM tags WHERE id = ?", (tag_id,)).fetchone()
        if not row:
            return False
        clash = self.db.execute(
            "SELECT id FROM tags WHERE name = ? AND id <> ?", (name, tag_id)
        ).fetchone()
        if clash:
            raise ValueError(f"tag_name_taken:{name}")
        # Snapshot the indexed values BEFORE the rename — afterwards the old tag string
        # is unrecoverable, and FTS5 needs it verbatim to remove the stale terms.
        snapshot = self._fts_snapshot(self._items_with_tag(tag_id))
        self.db.execute("UPDATE tags SET name = ? WHERE id = ?", (name, tag_id))
        self.db.commit()
        self._resync_fts(snapshot)
        return True

    def _tag_ancestors(self, tag_id: int) -> list[int]:
        """Every id above ``tag_id``, nearest parent first. Empty for a root.

        Shared by the two guards that keep the taxonomy acyclic — ``set_tag_parent``, which
        refuses an edge that would close a loop, and ``merge_tags``, which has to notice
        that the tag it is folding away sits ABOVE the survivor. They had one walk between
        them and only one of them had it.

        The visited set is load-bearing rather than defensive: these are the guards that
        prevent cycles, so they cannot assume the data has none yet, and a walk without it
        would hang on exactly the rows they exist to clean up.
        """
        out: list[int] = []
        seen: set[int] = set()
        row = self.db.execute("SELECT parent_id FROM tags WHERE id = ?", (tag_id,)).fetchone()
        cursor: int | None = row["parent_id"] if row else None
        while cursor is not None and cursor not in seen:
            out.append(cursor)
            seen.add(cursor)
            row = self.db.execute("SELECT parent_id FROM tags WHERE id = ?", (cursor,)).fetchone()
            cursor = row["parent_id"] if row else None
        return out

    def set_tag_parent(self, tag_id: int, parent_id: int | None) -> bool:
        """Re-parent a tag. ``None`` makes it a root.

        Rejects cycles — including a tag becoming its own parent. The chat-folders
        hierarchy this mirrors has no such guard, so A→B→A is constructible there; a
        cycle here would make any recursive walk of the taxonomy hang.
        """
        if not self.db.execute("SELECT id FROM tags WHERE id = ?", (tag_id,)).fetchone():
            return False
        if parent_id is not None:
            if parent_id == tag_id:
                raise ValueError("tag_cycle")
            if not self.db.execute("SELECT id FROM tags WHERE id = ?", (parent_id,)).fetchone():
                raise ValueError(f"no such parent tag: {parent_id}")
            # If tag_id is already above the proposed parent, this edge closes a loop.
            if tag_id in self._tag_ancestors(parent_id):
                raise ValueError("tag_cycle")
        self.db.execute("UPDATE tags SET parent_id = ? WHERE id = ?", (parent_id, tag_id))
        self.db.commit()
        return True

    def merge_tags(self, source_id: int, target_id: int) -> dict:
        """Fold ``source_id`` into ``target_id``: every item tagged source becomes tagged
        target, then the source tag is deleted.

        Returns ``{"moved": n, "already": n}`` — items that gained the target tag versus
        items that already carried it. Provenance follows the more human of the two: if
        either membership was user-authored the merged one is, so a merge can never
        downgrade a user's tag into something enrichment may overwrite.

        Raises :class:`LookupError` naming the side that does not exist, and
        :class:`ValueError` for a merge that is refused on its merits (folding a tag into
        itself). The two are distinct because they are different answers: a caller can fix
        an invalid merge, and cannot fix a tag that is not there.

        🪤 THIS USED TO RETURN ``{"moved": 0, "already": 0}`` FOR A TAG THAT DOES NOT EXIST,
        which is byte-identical to a legitimate merge of a tag carrying no items. So the
        route above reported ``ok: true`` for ``POST /api/knowledge/tags/999999/merge`` and
        a caller had no field to tell "I folded an empty tag" from "there was no such tag".
        A success shape must not be able to mean "nothing happened because the subject was
        absent".
        """
        if source_id == target_id:
            raise ValueError("cannot merge a tag into itself")
        src = self.db.execute(
            "SELECT id, parent_id FROM tags WHERE id = ?", (source_id,)
        ).fetchone()
        tgt = self.db.execute("SELECT id FROM tags WHERE id = ?", (target_id,)).fetchone()
        if not src or not tgt:
            missing = "source" if not src else "target"
            missing_id = source_id if not src else target_id
            raise LookupError(f"no such tag: {missing} id {missing_id}")
        rows = self.db.execute(
            "SELECT item_id, source FROM item_tags WHERE tag_id = ?", (source_id,)
        ).fetchall()
        # Before anything moves: both sides' items change indexed tag text.
        snapshot = self._fts_snapshot(
            [r["item_id"] for r in rows] + self._items_with_tag(target_id)
        )
        moved = already = 0
        now = utc_now_iso()
        with self.db.held():
            self.db.execute("BEGIN")
            try:
                for row in rows:
                    existing = self.db.execute(
                        "SELECT source FROM item_tags WHERE item_id = ? AND tag_id = ?",
                        (row["item_id"], target_id),
                    ).fetchone()
                    if existing:
                        already += 1
                        if "user" in (existing["source"], row["source"]):
                            self.db.execute(
                                "UPDATE item_tags SET source = 'user' "
                                "WHERE item_id = ? AND tag_id = ?",
                                (row["item_id"], target_id),
                            )
                    else:
                        self.db.execute(
                            "INSERT INTO item_tags (item_id, tag_id, source, added_at) "
                            "VALUES (?, ?, ?, ?)",
                            (row["item_id"], target_id, row["source"] or "user", now),
                        )
                        moved += 1
                # 🔴 THE SURVIVOR TAKES THE SOURCE'S PLACE FIRST, or the merge mints a cycle.
                # Folding a tag into one nested underneath it is a legitimate merge ("these are
                # the same thing; keep the child's name"), and the blanket re-parent below
                # pointed the target's own ancestor chain back at the target. Measured, both
                # shapes:
                #
                #   parent into its child        `zfs` > `homelab`  → homelab.parent = homelab
                #   grandparent into grandchild  `a` > `b` > `c`    → b.parent = c, c.parent = b
                #
                # so the depth-1 case is a self-cycle and deeper ones are longer loops (#761).
                # Neither is cosmetic: `TagManager.tsx` builds roots as `parent_id === null` and
                # children one level below them, so a tag inside a cycle is neither and falls
                # through to the straggler append at the bottom of the list — rendered flat and
                # detached from where the user filed it, along with everything beneath it. Any
                # `WITH RECURSIVE` consumer of `parent_id` added later would not terminate at all.
                #
                # `set_tag_parent` refuses exactly this via `_tag_ancestors`; this path had no
                # guard at all. Reassigning rather than refusing, because the merge itself is
                # valid: the source is being deleted, so the target inherits its position in the
                # tree. That generalizes the depth-1 answer (a root's child becomes a root)
                # instead of special-casing it, and it keeps the branch where the user had it
                # when the source was not a root.
                if source_id in self._tag_ancestors(target_id):
                    self.db.execute(
                        "UPDATE tags SET parent_id = ? WHERE id = ?",
                        (src["parent_id"], target_id),
                    )
                # Children of the source follow it to the target rather than being orphaned.
                # `id != ?` keeps this correct independently of the statement above rather than
                # by ordering alone.
                self.db.execute(
                    "UPDATE tags SET parent_id = ? WHERE parent_id = ? AND id != ?",
                    (target_id, source_id, target_id),
                )
                self.db.execute("DELETE FROM item_tags WHERE tag_id = ?", (source_id,))
                self.db.execute("DELETE FROM tags WHERE id = ?", (source_id,))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        self._resync_fts(snapshot)
        return {"moved": moved, "already": already}

    def delete_tag(self, tag_id: int) -> bool:
        """Remove a tag from the taxonomy and from every item carrying it.

        Children are re-parented to root rather than deleted (the ``ON DELETE SET NULL``
        on the self-FK). Deleting a parent should not silently destroy the branch beneath
        it — that is the one behavior of the chat-folders precedent worth keeping.
        """
        if not self.db.execute("SELECT id FROM tags WHERE id = ?", (tag_id,)).fetchone():
            return False
        snapshot = self._fts_snapshot(self._items_with_tag(tag_id))
        self.db.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
        self.db.commit()
        self._resync_fts(snapshot)
        return True

    def _items_with_tag(self, tag_id: int) -> list[str]:
        """Item ids currently carrying *tag_id*."""
        return [
            r["item_id"]
            for r in self.db.execute(
                "SELECT item_id FROM item_tags WHERE tag_id = ?", (tag_id,)
            ).fetchall()
        ]

    def _fts_snapshot(self, item_ids: list[str]) -> list[tuple]:
        """Capture ``(rowid, title, content, tags)`` as currently INDEXED, for later
        removal from the FTS index.

        Must be called BEFORE the tag rows change. An external-content FTS5 index cannot
        be asked "what did you store for this row?" — the ``'delete'`` command requires
        the caller to hand back the exact column values that were inserted, so a
        rename/merge/delete has to snapshot them first or it can never remove them.
        """
        out: list[tuple] = []
        for item_id in dict.fromkeys(item_ids):
            row = self.db.execute(
                "SELECT i.rowid AS rowid, s.title AS title, s.content AS content, "
                "       s.tags AS tags "
                "FROM items i JOIN items_fts_src s ON s.rowid = i.rowid WHERE i.id = ?",
                (item_id,),
            ).fetchone()
            if row is not None:
                out.append((row["rowid"], row["title"], row["content"], row["tags"]))
        return out

    def _resync_fts(self, snapshot: list[tuple]) -> None:
        """Re-index the snapshotted rows so the indexed tag text matches the tag rows.

        This is the FIFTH FTS write path, and it did not exist before tags became rows: a
        rename/merge/delete changes an item's searchable tag text without touching the
        item itself. Miss it and tag search rots silently as the taxonomy is curated —
        writes keep succeeding while results drift.

        The removal MUST use FTS5's ``'delete'`` command with the pre-change values from
        :meth:`_fts_snapshot`. A plain ``DELETE FROM items_fts WHERE rowid = ?`` is a
        SILENT NO-OP on an external-content table (measured: the old term keeps matching
        after the delete+insert, so a renamed tag stays findable under BOTH names) — and
        passing the wrong values to ``'delete'`` corrupts the posting list without
        raising, which ``integrity-check`` does not detect.
        """
        for rowid, title, content, tags in snapshot:
            self.db.execute(
                "INSERT INTO items_fts (items_fts, rowid, title, content, tags) "
                "VALUES ('delete', ?, ?, ?, ?)",
                (rowid, title, content, tags),
            )
            fresh = self.db.execute(
                "SELECT title, content, tags FROM items_fts_src WHERE rowid = ?", (rowid,)
            ).fetchone()
            if fresh is None:
                continue  # the item itself is gone; the removal above is the whole job
            self.db.execute(
                "INSERT INTO items_fts (rowid, title, content, tags) VALUES (?, ?, ?, ?)",
                (rowid, fresh["title"], fresh["content"], fresh["tags"]),
            )
        self.db.commit()

    # ── Collections ──────────────────────────────────────────────────────────

    VALID_READ_STATES = ("unread", "reading", "read")
    VALID_COLLECTION_KINDS = ("manual", "smart")

    #: Ceiling on a shelf name. A shelf name renders as a chip in the Library filter rail, so an
    #: unbounded one is a layout weapon rather than merely a long stored string — measured, a
    #: 10,000-character name was accepted and rendered as a single pill ~15x the viewport width,
    #: pushing every sibling shelf chip out of reach (#393).
    #:
    #: 200 is the ceiling `tasks/hierarchy.MAX_NAME_LEN` and `artifacts/models.MAX_NAME_LEN`
    #: already enforce on a user-facing container name, so the three agree instead of each
    #: inventing a number. Over-long is REFUSED, not truncated, for `clean_name`'s reason: the
    #: user never asked for a name they did not type, and a silently truncated name can collide
    #: with one that already exists — which this surface turns into a `collection_name_taken`.
    MAX_COLLECTION_NAME_LEN = 200

    def _clean_collection_name(self, name: str) -> str:
        """A validated shelf name: stripped, non-empty, within :data:`MAX_COLLECTION_NAME_LEN`.

        Shared by BOTH doors. `create_collection` and `update_collection` each repeated the
        strip-and-reject-empty pair, and a cap added to only one of them would leave an
        unusable name reachable through the other — exactly the argument `update_collection`
        already makes for the clash guard ("guarding only create would leave the rail reachable
        by the other door").
        """
        text = (name or "").strip()
        if not text:
            raise ValueError("collection name is required")
        if len(text) > self.MAX_COLLECTION_NAME_LEN:
            raise ValueError(
                f"collection name must be at most {self.MAX_COLLECTION_NAME_LEN} characters "
                f"(got {len(text)})"
            )
        return text

    def _collection_name_clash(self, name: str, *, exclude_id: str = "") -> bool:
        """Whether another shelf already carries ``name`` (case-insensitively).

        🔴 The `collections` table has `name TEXT NOT NULL` and no UNIQUE, while `tags` has
        `name TEXT NOT NULL UNIQUE` — so the surface right next to this one enforced what this
        one did not, and two shelves called "ZFS incident evidence" both returned 201 and
        rendered as indistinguishable chips in the rail (#755).

        Compared case-INSENSITIVELY, unlike the tags UNIQUE index: two chips reading "Evidence"
        and "evidence" are as indistinguishable to a reader as two identical ones, and telling
        them apart by their UUID deep-link is not an affordance. A guard is only worth having
        if it covers the case a human cannot see.
        """
        folded = (name or "").strip().casefold()
        if not folded:
            return False
        for row in self.db.execute("SELECT id, name FROM collections").fetchall():
            if str(row["id"]) == exclude_id:
                continue
            if str(row["name"] or "").strip().casefold() == folded:
                return True
        return False

    def create_collection(
        self, *, name: str, kind: str = "manual", query: str = "", icon: str = ""
    ) -> str:
        """Create a shelf. Returns its id.

        A MANUAL collection holds an explicit membership list; a SMART one stores a
        query re-run on every read, so it stays current as items arrive without any
        backfill. A smart collection with no query would silently match nothing, so
        that is rejected rather than created as a shelf that looks broken.
        """
        name = self._clean_collection_name(name)
        # Typed code, mirroring `rename_tag`'s `tag_name_taken:<name>` — the sibling guard this
        # surface was missing. The handler turns it into a 409 naming the shelf.
        if self._collection_name_clash(name):
            raise ValueError(f"collection_name_taken:{name}")
        if kind not in self.VALID_COLLECTION_KINDS:
            raise ValueError(
                f"unknown collection kind {kind!r}; expected one of "
                f"{list(self.VALID_COLLECTION_KINDS)}"
            )
        if kind == "smart" and not (query or "").strip():
            raise ValueError("a smart collection requires a query")
        cid = str(uuid4())
        now = utc_now_iso()
        # New shelves land at the end of the rail rather than the top: the user's
        # existing order is theirs, and silently reshuffling it on every create is
        # the kind of "helpful" the ordering column exists to prevent.
        nxt = self.db.execute("SELECT COALESCE(MAX(position), -1) + 1 AS p FROM collections")
        position = int(nxt.fetchone()["p"])
        self.db.execute(
            "INSERT INTO collections (id, name, kind, query, icon, position, created_at, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (cid, name, kind, (query or "").strip(), icon or "", position, now, now),
        )
        self.db.commit()
        return cid

    def list_collections(self) -> list[dict]:
        """Every shelf in rail order, each with its item count.

        A smart collection's count is deliberately NOT computed here: it would mean
        running one search per shelf on every list call. The rail shows manual counts
        and resolves a smart shelf when the user opens it.
        """
        rows = self.db.execute(
            "SELECT c.*, ("
            "  SELECT COUNT(*) FROM collection_items ci WHERE ci.collection_id = c.id"
            ") AS item_count "
            "FROM collections c ORDER BY c.position, c.created_at"
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if d.get("kind") == "smart":
                d["item_count"] = None  # unknown until resolved; see the docstring
            out.append(d)
        return out

    def get_collection(self, collection_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM collections WHERE id = ?", (collection_id,)).fetchone()
        return dict(row) if row else None

    def update_collection(self, collection_id: str, **fields) -> bool:
        """Rename / re-icon / re-query / reorder a shelf. Returns False if absent."""
        allowed = {"name", "kind", "query", "icon", "position"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return False
        if "kind" in sets and sets["kind"] not in self.VALID_COLLECTION_KINDS:
            raise ValueError(f"unknown collection kind {sets['kind']!r}")
        # Guard the combination, not just each field: switching an existing shelf to
        # smart without a query (stored or supplied) would leave it permanently empty.
        if sets.get("kind") == "smart" and not (sets.get("query") or "").strip():
            existing = self.get_collection(collection_id) or {}
            if not (existing.get("query") or "").strip():
                raise ValueError("a smart collection requires a query")
        # A RENAME onto an existing name is the same collision as a duplicate create, and
        # guarding only create would leave the rail reachable by the other door. `exclude_id`
        # so re-saving a shelf under its own name (a no-op rename, or an icon change that
        # resends `name`) is not refused as a clash with itself.
        if "name" in sets:
            renamed = self._clean_collection_name(str(sets["name"] or ""))
            sets["name"] = renamed
            if self._collection_name_clash(renamed, exclude_id=collection_id):
                raise ValueError(f"collection_name_taken:{renamed}")
        sets["updated_at"] = utc_now_iso()
        cols = ", ".join(f"{k} = ?" for k in sets)
        cur = self.db.execute(
            f"UPDATE collections SET {cols} WHERE id = ?",  # noqa: S608 — keys allowlisted
            (*sets.values(), collection_id),
        )
        self.db.commit()
        return cur.rowcount > 0

    def delete_collection(self, collection_id: str) -> bool:
        """Remove a shelf. Membership rows go with it; the ITEMS are untouched —
        a shelf is a view onto the library, not a container that owns its contents."""
        self.db.execute("DELETE FROM collection_items WHERE collection_id = ?", (collection_id,))
        cur = self.db.execute("DELETE FROM collections WHERE id = ?", (collection_id,))
        self.db.commit()
        return cur.rowcount > 0

    def add_to_collection(self, collection_id: str, item_id: str) -> bool:
        """Shelve an item. Idempotent (the composite PK absorbs a repeat).

        Returns False when the shelf or item doesn't exist — a membership row pointing
        at a missing item would surface as a phantom entry in the shelf view.
        """
        if not self.get_collection(collection_id):
            return False
        if not self.db.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone():
            return False
        self.db.execute(
            "INSERT OR IGNORE INTO collection_items (collection_id, item_id, added_at) "
            "VALUES (?, ?, ?)",
            (collection_id, item_id, utc_now_iso()),
        )
        self.db.commit()
        # The page's `collections:` block changed while the item row did not, so the
        # projection has to be told. See `rearm_vault_projection` for why not `updated_at`.
        self.rearm_vault_projection(item_id)
        return True

    def remove_from_collection(self, collection_id: str, item_id: str) -> bool:
        cur = self.db.execute(
            "DELETE FROM collection_items WHERE collection_id = ? AND item_id = ?",
            (collection_id, item_id),
        )
        self.db.commit()
        if cur.rowcount > 0:
            self.rearm_vault_projection(item_id)  # as in `add_to_collection`
        return cur.rowcount > 0

    def collections_for_item(self, item_id: str) -> list[dict]:
        """Every MANUAL shelf holding this item. One item can sit on many shelves."""
        rows = self.db.execute(
            "SELECT c.* FROM collections c JOIN collection_items ci ON ci.collection_id = c.id "
            "WHERE ci.item_id = ? ORDER BY c.position, c.created_at",
            (item_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def resolve_collection(self, collection_id: str, limit: int = 50) -> list[dict]:
        """The items on a shelf.

        Manual: the membership join, newest-shelved first. Smart: the stored query run
        through hybrid retrieval, so the shelf reflects the library as it is now — that
        live-ness is the whole point of a smart collection, and it is also why this is a
        read-time resolve rather than a materialized list.

        Archived items are excluded from both kinds: an archive is the user saying "not
        in my active library", and a shelf is an active-library view.
        """
        coll = self.get_collection(collection_id)
        if not coll:
            return []
        if coll.get("kind") == "smart":
            query = (coll.get("query") or "").strip()
            if not query:
                return []
            from personalclaw.knowledge.retrieval import HybridRetriever

            hits = HybridRetriever(self).search(query, limit=limit)
            # Re-read each hit as a full item so a smart shelf and a manual one hand
            # the UI the SAME shape; a retrieval hit is a search projection, not an item.
            out = []
            for h in hits:
                item = self.get_item(h.get("id"))
                if item and not item.get("is_archived"):
                    out.append(item)
            return out
        rows = self.db.execute(
            "SELECT i.* FROM items i JOIN collection_items ci ON ci.item_id = i.id "
            "WHERE ci.collection_id = ? AND COALESCE(i.is_archived, 0) = 0 "
            "ORDER BY ci.added_at DESC LIMIT ?",
            (collection_id, limit),
        ).fetchall()
        return self._serialize_items(rows)

    # ── Item curation ────────────────────────────────────────────────────────

    def set_read_state(self, item_id: str, state: str) -> bool:
        """Set an item's read state. Enrichment-style write: does NOT touch
        `updated_at`, because marking something read is not editing it and would
        otherwise reorder a recency-sorted library out from under the user."""
        if state not in self.VALID_READ_STATES:
            raise ValueError(
                f"unknown read state {state!r}; expected one of {list(self.VALID_READ_STATES)}"
            )
        if not self.db.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone():
            return False
        self.update_item(item_id, touch=False, read_state=state)
        return True

    def set_favorited(self, item_id: str, value: bool) -> bool:
        """Star / unstar. Also a non-touching write, for the same reason."""
        if not self.db.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone():
            return False
        self.update_item(item_id, touch=False, favorited=1 if value else 0)
        return True

    # ── Reading annotations ──────────────────────────────────────────────────

    #: A highlight longer than this is a mis-drag (or a select-all), not a passage worth
    #: keeping, and storing the whole article as its own annotation is worse than
    #: refusing. Roughly two long paragraphs.
    MAX_ANNOTATION_QUOTE = 2000

    def add_annotation(
        self, item_id: str, quote: str, *, occurrence: int = 0, note: str = ""
    ) -> dict | None:
        """Persist one reading highlight against an item. Returns the row, or None if
        the item does not exist.

        Like read-state and favorites this is a NON-TOUCHING write: highlighting a
        passage is reading, not editing, so it must not reorder a recency-sorted
        library. Nothing here writes `items.updated_at`.
        """
        quote = (quote or "").strip()
        if not quote:
            raise ValueError("a highlight needs a quote")
        if len(quote) > self.MAX_ANNOTATION_QUOTE:
            raise ValueError(
                f"quote is {len(quote)} chars; the limit is {self.MAX_ANNOTATION_QUOTE}"
            )
        if occurrence < 0:
            raise ValueError("occurrence must be >= 0")
        if not self.db.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone():
            return None
        row_id = str(uuid4())
        now = utc_now_iso()
        self.db.execute(
            "INSERT INTO annotations (id, item_id, quote, occurrence, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (row_id, item_id, quote, int(occurrence), (note or "").strip(), now),
        )
        self.db.commit()
        return {
            "id": row_id,
            "item_id": item_id,
            "quote": quote,
            "occurrence": int(occurrence),
            "note": (note or "").strip(),
            "created_at": now,
        }

    def list_annotations(self, item_id: str) -> list[dict]:
        """This item's highlights, oldest first — reading order, which for a document
        read top-to-bottom is also roughly document order, and is stable under
        re-render in a way a similarity or recency sort is not."""
        rows = self.db.execute(
            "SELECT id, item_id, quote, occurrence, note, created_at FROM annotations "
            "WHERE item_id = ? ORDER BY created_at ASC, id ASC",
            (item_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_annotation(self, annotation_id: str) -> bool:
        """Remove one highlight. False when it was already gone."""
        cur = self.db.execute("DELETE FROM annotations WHERE id = ?", (annotation_id,))
        self.db.commit()
        return bool(cur.rowcount)

    # ── Bulk curation ────────────────────────────────────────────────────────

    #: Ops :meth:`bulk_apply` accepts. ``delete`` is deliberately absent — see the
    #: method docstring.
    BULK_OPS = (
        "collect",
        "uncollect",
        "read_state",
        "favorite",
        "archive",
        "restore",
        "pin",
    )

    def bulk_apply(self, op: str, item_ids: list[str], **args) -> dict:
        """Apply one curation op to many items, reporting per-item outcomes.

        Returns ``{"changed": [...], "unchanged": [...], "missing": [...]}``. Every op
        is per-item best-effort: a selection can go stale between the click and the
        request, and 38-of-40 is a useful answer where a wholesale failure is not.
        ``unchanged`` means the item already had that state — worth distinguishing from
        a failure so the UI can say "8 were already read".

        ``delete`` is NOT an op here, mirroring the deliberate exclusion in the chat
        bulk endpoint (``dashboard/session_bulk.py``): every op above is reversible,
        and putting an irreversible one beside them is a mis-click away from data loss.
        Deleting stays the single-item path with its own confirmation.

        Ops and their args:
          * ``collect`` / ``uncollect`` — ``collection_id``
          * ``read_state`` — ``state`` (one of :attr:`VALID_READ_STATES`)
          * ``favorite`` / ``pin`` / ``archive`` / ``restore`` — ``value`` (bool;
            ``archive``/``restore`` ignore it, the op name carries the direction)

        Raises ``ValueError`` for an unknown op or a missing/invalid arg, so a caller
        that forgot an argument gets a typed refusal rather than a silent no-op over
        every selected item.
        """
        if op not in self.BULK_OPS:
            raise ValueError(f"unknown bulk op {op!r}; expected one of {list(self.BULK_OPS)}")

        collection_id = str(args.get("collection_id") or "")
        if op in ("collect", "uncollect"):
            if not collection_id:
                raise ValueError(f"{op} requires collection_id")
            coll = self.get_collection(collection_id)
            if coll is None:
                raise ValueError(f"no such collection: {collection_id}")
            # A smart shelf resolves its membership from a query at read time, so a
            # stored row would be ignored by its own reads. Refuse loudly rather than
            # writing rows that do nothing (the same rule the single-item route uses).
            if coll.get("kind") == "smart":
                raise ValueError("smart_collection_immutable")

        state = str(args.get("state") or "")
        if op == "read_state" and state not in self.VALID_READ_STATES:
            raise ValueError(
                f"read_state requires state in {list(self.VALID_READ_STATES)}; got {state!r}"
            )
        # `favorite`/`pin` set what `value` spells (on when it is left out): `bool("false")` is
        # True, so a body unpinning items sent as text pinned them.
        said = yes_or_no(args.get("value", True))
        if said is None and op in ("favorite", "pin"):
            raise ValueError(f"{op} requires value true or false; got {args.get('value')!r}")
        value = said is True

        changed: list[str] = []
        unchanged: list[str] = []
        missing: list[str] = []

        for item_id in item_ids:
            row = self.db.execute(
                "SELECT read_state, favorited, is_archived, is_pinned FROM items WHERE id = ?",
                (item_id,),
            ).fetchone()
            if row is None:
                missing.append(item_id)
                continue

            did = False
            if op == "collect":
                # add_to_collection is idempotent (INSERT OR IGNORE), so ask first
                # whether this is genuinely a change — otherwise re-shelving 40 items
                # would report 40 changes and no-ops alike.
                already = self.db.execute(
                    "SELECT 1 FROM collection_items WHERE collection_id = ? AND item_id = ?",
                    (collection_id, item_id),
                ).fetchone()
                did = not already and self.add_to_collection(collection_id, item_id)
            elif op == "uncollect":
                did = self.remove_from_collection(collection_id, item_id)
            elif op == "read_state":
                did = (row["read_state"] or "unread") != state and self.set_read_state(
                    item_id, state
                )
            elif op == "favorite":
                did = bool(row["favorited"]) != value and self.set_favorited(item_id, value)
            elif op in ("archive", "restore"):
                want = op == "archive"
                if bool(row["is_archived"]) != want:
                    # A touching write, unlike read-state/favorite: archiving IS a
                    # change to the item's standing in the library, not a reading note.
                    self.update_item(item_id, is_archived=1 if want else 0)
                    did = True
            elif op == "pin":
                if bool(row["is_pinned"]) != value:
                    self.update_item(item_id, is_pinned=1 if value else 0)
                    did = True

            (changed if did else unchanged).append(item_id)

        return {"changed": changed, "unchanged": unchanged, "missing": missing}

    def close(self):
        self.db.close()
