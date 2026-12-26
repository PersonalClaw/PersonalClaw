"""The dashboard-as-views registry.

One JSON store under the home — ``dashboard_views.json`` — holds the composable
home: named VIEWS over one widget registry. A view is an ordered list of tile
REFS + size hints, never coordinates. The retirement's law (DashboardPage.tsx:24 —
"the customizable grid + per-user layout persistence were retired") stays law: a
tile has a ``ref``, a ``size``, and an ``order`` index, and **nothing spatial** —
no x/y/w/h grid, no drag canvas.

Two facts make byte-identical safety hold:

1. **Presets are read-only.** The "Overview" preset's CORE composition (the eight
   first-party widgets in today's order) is code-defined and immutable — CRUD
   refuses to edit or delete a preset. First-party widgets stay hard imports; the
   registry covers artifact-backed tiles ONLY.
2. **The registry is additive.** Artifact tiles (``artifact:<slug>``) pinned to a
   view are user data, overlaid onto the active view. An EMPTY registry ⇒ no
   artifact tiles ⇒ the dashboard renders exactly today's fixed layout. That is the
   critical safety property: a fresh install sees the current ``DashboardPage``.

So the on-disk store persists only what is user-owned: user-created views (full) and
the artifact tiles overlaid on each view (presets included). A preset's core refs are
never written — they are reconstructed from code on every load, so a preset can never
drift from the shipped layout.

Each user view, and each tile pinned to a view, is a record of its own to a sync and to a
restore's merge (the ``dashboard_views`` inventory entry): a tile pinned on another machine
arrives in the view it was pinned to here too. Every write re-reads the file under its lock
(``record_files.locked``), which those hold as well, so neither writes over the other.

A pinned tile's record also holds what its widget KEEPS (``kept``): what a person ticked, typed or
added in it, which the widget's sealed frame cannot store itself (:func:`keep_tile_values`). It
goes when the tile is removed, but for a few minutes in memory for an Undo (:func:`restore_tile`),
and no list of views carries it. Being in this file, it goes wherever the file does: into every
backup, and to the person's other homes with a sync.

``ambient.tiles_enabled`` is the master switch over exactly that additive registry, and
fact 2 above is why it can be honoured in one place: OFF means the overlay reads as empty
(:func:`_overlay_tiles`) and a new pin is REFUSED (:func:`add_tile`), which by that fact is
identical to the fixed shipped layout. It gates COMPOSITION and WRITES, never the stored
data — turning the composable home off must not destroy pins, and turning it back on must
restore exactly the view the user had. The switch had shipped with a Settings control and no
reader at all (issue #3490); the two bounds beside it (``max_tiles``,
``default_refresh_ttl_secs``) were already read here and in ``tile_refresh.py``, so the
section's master switch was the only inert one.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from personalclaw import bounded_log, record_files
from personalclaw.atomic_write import atomic_write
from personalclaw.config import loader as config_loader


def config_dir() -> Path:
    """The active home, re-resolved per call — see :func:`personalclaw.config.loader.config_dir`.

    DEFINED here rather than imported: this module can be imported lazily, and an
    import-time binding captures whatever the name pointed at on first use (#2443).
    """
    return config_loader.config_dir()


logger = logging.getLogger(__name__)

_STORE_FILENAME = "dashboard_views.json"

#: A tile size is a HINT to the band's flow layout, not coordinates.
_SIZES = ("s", "m", "l", "full")
#: Who added a tile. An ``agent`` row is a PROPOSAL (renders with an accept/dismiss
#: chip); the agent never silently rearranges the user's home (propose-don't-pin).
_ADDED_BY = ("user", "agent")
#: How a tile stays fresh. ``view`` (a bound automation trigger) is NOT here until
#: its runtime is — see :class:`TileRefresh`.
_REFRESH_MODES = ("manual", "ttl")
#: How much one pinned widget may keep: how many names, and the UTF-8 bytes of them all as JSON.
#: The text comes from the widget's own script, and every read of the views reads this file. The
#: page holds the same two numbers (``KEPT_MOST`` in ``keptValues.ts``).
KEPT_MAX_NAMES = 64
KEPT_MAX_BYTES = 32 * 1024
#: How many open pages' save numbers a tile remembers: of those that saved last, by the time of each
#: save (:func:`keep_tile_values`).
_KEPT_MAX_PAGES = 8
#: How many removed tiles can still be put back, and for how long (:func:`restore_tile`).
_REMOVED_MAX = 8
_REMOVED_FOR_SECS = 5 * 60

#: The Overview preset id — the default home.
PRESET_OVERVIEW_ID = "overview"

#: The eight core widgets in today's ``DashboardPage`` order (HeroPulse, ActionCenter,
#: ActiveWork, Tasks, Suggestions, Discover, Schedule/"Recent activity", SystemHealth).
#: This is the Overview preset's DECLARED composition — the FE renders the fixed
#: layout for ``core:`` refs (first-party widgets stay hard imports), so the schema is
#: composition-ready for the later compose-editor without making the render dynamic.
_OVERVIEW_CORE_REFS = (
    "core:hero-pulse",
    "core:action-center",
    "core:active-work",
    "core:tasks",
    "core:suggestions",
    "core:discover",
    "core:schedule",
    "core:system-health",
)


#: The Needs you preset id (``#/mission-control``): every ask waiting on your answer. The id is a
#: persisted overlay key and every link's address, so it keeps its old name.
PRESET_MISSION_CONTROL_ID = "mission-control"

#: Needs you's one group ref: what waits on YOU to answer, then what to review. Same
#: DECLARED-composition contract as ``_OVERVIEW_CORE_REFS`` — the FE renders a fixed layout for this
#: ``core:`` ref (``GROUP_REFS`` in ``web/src/pages/dashboard/NeedsYouPage.tsx``), sourced from the
#: waiting list, so the schema is composition-ready without making the render dynamic. Running work
#: and what finished moved to Home's Overview. The ``group-`` segment is load bearing: it keeps a
#: group ref from colliding with a same-named Overview widget.
_MISSION_CONTROL_CORE_REFS = ("core:group-needs-you",)


class PresetLockedError(Exception):
    """Raised when a write targets a locked preset (edit/delete refused)."""


class ViewNotFoundError(Exception):
    """Raised when a view id resolves to no preset and no user view."""


class TileRefused(Exception):
    """Raised when a save of what a widget keeps, or an Undo, is not taken. ``code`` names why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class _RemovedTile:
    """A tile taken off a view: its whole record, and where it stood."""

    record: dict
    before: str | None
    after: str | None
    index: int
    at: float


#: The last tiles taken off, by store, view and ref, oldest first. In memory only: off the page
#: means off the disk, and a restarted gateway has forgotten them.
_removed: dict[tuple[Path, str, str], _RemovedTile] = {}


@dataclass
class TileDataNode:
    """One data source feeding a live tile's skeleton.

    A "bound data workflow" in its degenerate case (one action node) — so a data node
    IS an action-provider dispatch, and a tile's ``data`` list is the whole workflow. Its
    ``id`` is the binding name: a node with ``id: "runs"`` fills ``{{nodes.runs.output}}``
    in the skeleton.

    ``provider`` is checked against a READ-ONLY allowlist at refresh time
    (:data:`personalclaw.dashboard.tile_refresh.DATA_PROVIDERS`) — a TTL tile fires with no
    human present, so `bash` behind a dashboard panel would be an unattended-execution
    surface the user never consented to.
    """

    id: str
    provider: str
    config: dict = field(default_factory=dict)


@dataclass
class TileRefresh:
    """How a tile stays fresh.

    ``mode``:

    * ``manual`` — only the tile's refresh button (the default; a pinned static artifact).
    * ``ttl`` — re-render when ``ttl_secs`` have elapsed since the last refresh. The
      trigger-free cadence; ``0`` means "use ``AmbientConfig.default_refresh_ttl_secs``".

    ``mode: "view"`` (a bound automation view trigger) is deliberately absent: it
    is a later IN-PLACE ttl→view upgrade, and a declared
    mode with no runtime is the failure shape this repo has been burned by. Adding it
    later changes this literal and the dispatch in ``tile_refresh``, nothing else.

    ``skeleton`` is the slug of the artifact holding the ``{{...}}`` body — a SEPARATE
    artifact from the tile's own ``ref``. That split is the point: the skeleton is authored
    once (by a chat turn or a workflow stage) and stays intact, while the tile's artifact
    holds the RENDERED projection. Storing both in one artifact would mean the first refresh
    overwrote the very skeleton the next refresh needs.
    """

    mode: str = "manual"
    ttl_secs: int = 0
    skeleton: str = ""
    data: list[TileDataNode] = field(default_factory=list)


@dataclass
class DashboardTile:
    """One tile in a view: a content ref + a size hint + an order index.

    Deliberately carries NO x/y/w/h — the coordinate grid is the failure mode that
    got the bento dashboard retired. ``size`` + ``order`` feed a simple flow layout.
    """

    ref: str  # "core:<widget>" | "artifact:<slug>" — the ONLY content pointer
    size: str = "m"  # "s" | "m" | "l" | "full" — a flow-layout hint, never coordinates
    order: int = 0  # explicit ordering within the view
    added_by: str = "user"  # "user" | "agent" — agent rows are proposals
    #: The data seam. Still not spatial — a refresh binding, not a coordinate.
    refresh: TileRefresh = field(default_factory=TileRefresh)


@dataclass
class DashboardView:
    """A named view: ordered tile refs + size hints. ``preset`` locks it read-only."""

    id: str
    name: str
    icon: str | None = None
    nav_pinned: bool = False
    preset: bool = False
    tiles: list[DashboardTile] = field(default_factory=list)


def views_path() -> Path:
    """Home-scoped location of ``dashboard_views.json``."""
    return config_dir() / _STORE_FILENAME


def _empty_disk() -> dict:
    # ``views`` = user-created views (full); ``overlay`` = artifact tiles pinned to a
    # view id (presets included) — the only mutable surface on a locked preset.
    return {"views": [], "overlay": {}}


def _read_disk(*, strict: bool = False) -> dict:
    """The store's document: an empty one when there is no file.

    One that cannot be read — not JSON, or a ``views`` that is not a list, or an ``overlay`` that
    is not an object — reads as empty for a list (the failed read has kept a copy of it, said it
    once in the log and named it for the Doctor). Every write reads it *strict*, and is refused
    with ``record_files.Unreadable`` rather than replace the views and pinned tiles it could not
    read."""
    p = views_path()
    try:
        data = record_files.read(p, dict)
        if data is None:
            return _empty_disk()
        if not isinstance(data.get("views", []), list) or not isinstance(
            data.get("overlay", {}), dict
        ):
            raise record_files.not_the_store(
                p, 'it is JSON, but its "views" is not a list or its "overlay" not an object'
            )
    except record_files.Unreadable:
        if strict:
            raise
        return _empty_disk()
    data.setdefault("views", [])
    data.setdefault("overlay", {})
    return data


def _write_disk(data: dict) -> None:
    atomic_write(views_path(), json.dumps(data, indent=2) + "\n")


def _refresh_from_dict(d: object) -> TileRefresh:
    """Parse a tile's refresh binding. FAIL-OPEN (the storage convention for a
    user-facing availability surface): anything unreadable degrades to ``manual``, which
    refreshes only when the user presses the button. The opposite default would have a
    corrupt registry firing data fetches on a cadence nobody asked for."""
    if not isinstance(d, dict):
        return TileRefresh()
    mode = str(d.get("mode", "manual"))
    if mode not in _REFRESH_MODES:
        mode = "manual"
    try:
        ttl = int(d.get("ttl_secs", 0) or 0)
    except (TypeError, ValueError):
        ttl = 0
    nodes: list[TileDataNode] = []
    for raw in d.get("data") or []:
        if not isinstance(raw, dict):
            continue
        node_id = str(raw.get("id", "")).strip()
        provider = str(raw.get("provider", "")).strip()
        if not node_id or not provider:
            continue
        cfg = raw.get("config")
        nodes.append(
            TileDataNode(id=node_id, provider=provider, config=cfg if isinstance(cfg, dict) else {})
        )
    return TileRefresh(
        mode=mode,
        ttl_secs=max(0, ttl),
        skeleton=str(d.get("skeleton", "") or "").strip(),
        data=nodes,
    )


def _tile_from_dict(d: dict) -> DashboardTile:
    ref = str(d.get("ref", "")).strip()
    size = str(d.get("size", "m"))
    added_by = str(d.get("added_by", "user"))
    try:
        order = int(d.get("order", 0))
    except (TypeError, ValueError):
        order = 0
    return DashboardTile(
        ref=ref,
        size=size if size in _SIZES else "m",
        order=order,
        added_by=added_by if added_by in _ADDED_BY else "user",
        refresh=_refresh_from_dict(d.get("refresh")),
    )


def tiles_enabled() -> bool:
    """``ambient.tiles_enabled`` — whether the composable home composes at all.

    Fails OPEN (unreadable config ⇒ True) because the field's own default is True and this
    gates a read-only composition: a config blip must not blank a dashboard the user
    populated. That is the opposite polarity from a capability gate, deliberately — nothing
    here writes, fetches or spends.
    """
    try:
        return bool(config_loader.AppConfig.load().ambient.tiles_enabled)
    except Exception:
        logger.debug("ambient.tiles_enabled unreadable — composing tiles", exc_info=True)
        return True


def _overlay_tiles(data: dict, view_id: str) -> list[DashboardTile]:
    """Artifact tiles overlaid on ``view_id`` (sorted by order), from disk.

    Reads as EMPTY when ``ambient.tiles_enabled`` is off, which by the module docstring's
    fact 2 is exactly the shipped fixed layout. The rows stay on disk untouched.
    """
    raw = data["overlay"].get(view_id, [])
    if not isinstance(raw, list) or not tiles_enabled():
        return []
    tiles = [_tile_from_dict(t) for t in raw if isinstance(t, dict) and t.get("ref")]
    return sorted(tiles, key=lambda t: t.order)


def _overview_preset(data: dict) -> DashboardView:
    """Build the locked Overview preset: code-defined core refs + persisted overlay."""
    core = [
        DashboardTile(ref=ref, size="m", order=i, added_by="user")
        for i, ref in enumerate(_OVERVIEW_CORE_REFS)
    ]
    overlay = _overlay_tiles(data, PRESET_OVERVIEW_ID)
    # Overlay tiles order AFTER the core band (they append; the registry is additive).
    for j, t in enumerate(overlay):
        t.order = len(core) + j
    return DashboardView(
        id=PRESET_OVERVIEW_ID,
        name="Overview",
        icon="LayoutDashboard",
        nav_pinned=True,
        preset=True,
        tiles=core + overlay,
    )


def _mission_control_preset(data: dict) -> DashboardView:
    """Build the locked Needs you preset: its one group + persisted overlay."""
    core = [
        DashboardTile(ref=ref, size="m", order=i, added_by="user")
        for i, ref in enumerate(_MISSION_CONTROL_CORE_REFS)
    ]
    overlay = _overlay_tiles(data, PRESET_MISSION_CONTROL_ID)
    # Overlay tiles order AFTER the core band (they append; the registry is additive).
    for j, t in enumerate(overlay):
        t.order = len(core) + j
    return DashboardView(
        id=PRESET_MISSION_CONTROL_ID,
        name="Needs you",
        icon="Hand",
        nav_pinned=True,
        preset=True,
        tiles=core + overlay,
    )


def _presets(data: dict) -> list[DashboardView]:
    """All locked presets, in nav order. Overview stays FIRST — it is the default home,
    and a second preset must never displace it."""
    return [_overview_preset(data), _mission_control_preset(data)]


def _user_view_from_dict(d: dict) -> DashboardView:
    tiles = [_tile_from_dict(t) for t in d.get("tiles", []) if isinstance(t, dict) and t.get("ref")]
    return DashboardView(
        id=str(d.get("id", "")),
        name=str(d.get("name", "")),
        icon=(str(d["icon"]) if d.get("icon") else None),
        nav_pinned=bool(d.get("nav_pinned", False)),
        preset=False,
        tiles=sorted(tiles, key=lambda t: t.order),
    )


def load_views() -> list[DashboardView]:
    """Every view: locked presets first, then user-created views."""
    data = _read_disk()
    user = [_user_view_from_dict(v) for v in data["views"] if isinstance(v, dict) and v.get("id")]
    return [*_presets(data), *user]


def list_views() -> list[dict]:
    """Views as JSON-safe dicts — the ``/api/dashboard/views`` list payload."""
    return [asdict(v) for v in load_views()]


def get_view(view_id: str) -> DashboardView | None:
    for v in load_views():
        if v.id == view_id:
            return v
    return None


def _is_preset(view_id: str) -> bool:
    return any(p.id == view_id for p in _presets(_empty_disk()))


def create_view(name: str, icon: str | None = None) -> DashboardView:
    """Create an empty user view. The compose-editor (later) fills its tiles; the built-in
    views are presets, so a fresh user view starts empty and composable against this schema."""
    import uuid

    name = name.strip()
    if not name:
        raise ValueError("view name is required")
    view_id = uuid.uuid4().hex[:8]
    with record_files.locked(views_path()):
        data = _read_disk(strict=True)
        data["views"].append(
            {"id": view_id, "name": name, "icon": icon or None, "nav_pinned": False, "tiles": []}
        )
        _write_disk(data)
    return DashboardView(id=view_id, name=name, icon=icon or None, preset=False, tiles=[])


def update_view(view_id: str, patch: dict) -> DashboardView:
    """Update a user view's metadata. Presets refuse edit (they are code-locked)."""
    if _is_preset(view_id):
        raise PresetLockedError(f"'{view_id}' is a preset and cannot be edited")
    with record_files.locked(views_path()):
        data = _read_disk(strict=True)
        for v in data["views"]:
            if v.get("id") == view_id:
                # No coercion and no truthiness test: the handler has already established
                # that a present `name` is a non-blank `str` (#2992). `str(patch["name"])`
                # here is what turned `null` into the four-character name "None".
                if "name" in patch:
                    v["name"] = patch["name"]
                if "icon" in patch:
                    v["icon"] = str(patch["icon"]) if patch["icon"] else None
                if "nav_pinned" in patch:
                    v["nav_pinned"] = bool(patch["nav_pinned"])
                _write_disk(data)
                return _user_view_from_dict(v)
    raise ViewNotFoundError(view_id)


def delete_view(view_id: str) -> None:
    """Delete a user view. Presets refuse deletion."""
    if _is_preset(view_id):
        raise PresetLockedError(f"'{view_id}' is a preset and cannot be deleted")
    with record_files.locked(views_path()):
        data = _read_disk(strict=True)
        before = len(data["views"])
        data["views"] = [v for v in data["views"] if v.get("id") != view_id]
        if len(data["views"]) == before:
            raise ViewNotFoundError(view_id)
        data["overlay"].pop(view_id, None)
        _write_disk(data)


def _max_tiles() -> int:
    """The AmbientConfig cap on tiles per view (default 12)."""
    try:
        from personalclaw.config.loader import AppConfig

        return int(AppConfig.load().ambient.max_tiles)
    except Exception:
        return 12


def add_tile(view_id: str, ref: str, size: str = "m", added_by: str = "user") -> DashboardView:
    """Pin an artifact tile to a view (the pin-to-dashboard / propose path).

    Only ``artifact:<slug>`` refs are addable — first-party ``core:`` widgets stay
    hard imports and are never registry entries. Adding to a preset writes to
    the view's overlay, never the locked core composition. Bounded by ``max_tiles``.

    REFUSED while ``ambient.tiles_enabled`` is off, rather than written to a surface that
    renders nothing: a pin that reports success and then does not appear is a swallowed
    write, and the caller (the pin-to-dashboard control, an agent proposal) can only say so
    if this says no.
    """
    ref = ref.strip()
    if not tiles_enabled():
        raise ValueError(
            "the composable home is off — turn on Settings → Automations → Ambient surfaces → "
            "Composable home to pin artifact tiles"
        )
    if not ref.startswith("artifact:"):
        raise ValueError("only artifact:<slug> tiles can be added (core widgets are hard imports)")
    if size not in _SIZES:
        size = "m"
    if added_by not in _ADDED_BY:
        added_by = "user"
    if not _is_preset(view_id) and get_view(view_id) is None:
        raise ViewNotFoundError(view_id)

    cap = _max_tiles()
    with record_files.locked(views_path()):
        data = _read_disk(strict=True)
        tiles = data["overlay"].setdefault(view_id, [])
        if not isinstance(tiles, list):
            tiles = []
            data["overlay"][view_id] = tiles
        # Idempotent: pinning an already-pinned slug is a no-op (never a duplicate tile).
        if not any(isinstance(t, dict) and t.get("ref") == ref for t in tiles):
            if len([t for t in tiles if isinstance(t, dict)]) >= cap:
                raise ValueError(f"view is at its tile cap ({cap}); unpin one first")
            tiles.append({"ref": ref, "size": size, "order": len(tiles), "added_by": added_by})
            _write_disk(data)
    return get_view(view_id)  # type: ignore[return-value]


def set_tile_refresh(view_id: str, ref: str, patch: dict) -> DashboardTile:
    """Bind (or unbind) a tile's refresh. Returns the tile as stored.

    Validation happens in :func:`_refresh_from_dict`, so an unrecognized mode lands as
    ``manual`` rather than being rejected — the same fail-open the reader uses, applied at
    the write so what the caller reads back is what a refresh will actually honor.
    """
    ref = ref.strip()
    with record_files.locked(views_path()):
        data = _read_disk(strict=True)
        tiles = data["overlay"].get(view_id)
        if not isinstance(tiles, list):
            raise ViewNotFoundError(view_id)
        for t in tiles:
            if isinstance(t, dict) and t.get("ref") == ref:
                t["refresh"] = asdict(_refresh_from_dict(patch))
                _write_disk(data)
                return _tile_from_dict(t)
    raise ViewNotFoundError(f"{view_id}:{ref}")


def _overlay_row(data: dict, view_id: str, ref: str) -> dict:
    """The stored record of the tile ``ref`` pinned to ``view_id``."""
    tiles = data["overlay"].get(view_id)
    for t in tiles if isinstance(tiles, list) else []:
        if isinstance(t, dict) and t.get("ref") == ref.strip():
            return t
    raise ViewNotFoundError(f"{view_id}:{ref}")


def _kept_from_dict(d: object) -> tuple[dict[str, str], dict[str, dict]]:
    """A tile's kept values, and each open page's last save: its number and its time. A part that
    is not of its shape is left out: one bad value must not cost the widget the others."""
    raw = d if isinstance(d, dict) else {}
    values, saves = raw.get("values"), raw.get("saves")
    values = values if isinstance(values, dict) else {}
    saves = saves if isinstance(saves, dict) else {}
    return (
        {n: v for n, v in values.items() if isinstance(v, str)},
        {p: s for p, s in saves.items() if isinstance(s, dict) and type(s.get("number")) is int},
    )


def kept_tile_values(view_id: str, ref: str) -> dict[str, str]:
    """What the widget in this tile keeps, by name.

    A store that cannot be read is refused (``record_files.Unreadable``), never answered as
    nothing kept: the widget would open empty and look as if the changes were lost."""
    return _kept_from_dict(_overlay_row(_read_disk(strict=True), view_id, ref).get("kept"))[0]


def keep_tile_values(
    view_id: str, ref: str, changes: dict[str, str | None], *, page: str, number: int
) -> dict[str, str]:
    """Join what changed in a pinned widget into what its tile keeps. Returns all it keeps now.

    ``changes`` holds only the names that changed, ``None`` for one that is gone. They are joined
    name by name, so two clients with the widget open each keep what the other changed; for the
    same name the later save wins.

    ``page`` names one open page and ``number`` counts its saves, 1 first. A save that arrives
    after a later one of the same page changes nothing: it would put an old value over a newer.
    The numbers that stay are those of the pages that saved last, by the time of each save: a sync
    writes a record with its keys sorted, so the order they stand in says nothing.

    Only a tile the person keeps on Home takes a save; an agent's proposal does not. The record
    names neither the view nor the tile, so it could be kept by the artifact's slug instead, if a
    widget's values are ever to follow it off Home.
    """
    with record_files.locked(views_path()):
        data = _read_disk(strict=True)
        tile = _overlay_row(data, view_id, ref)
        if tile.get("added_by") == "agent":
            raise TileRefused(
                "tile_is_a_proposal", "Keep this widget on Home first, then it keeps your changes."
            )
        values, saves = _kept_from_dict(tile.get("kept"))
        if number <= saves.get(page, {}).get("number", 0):
            return values
        for name, value in changes.items():
            if value is None:
                values.pop(name, None)
            else:
                values[name] = value
        as_json = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
        size = len(as_json.encode("utf-8", "surrogatepass"))
        if len(values) > KEPT_MAX_NAMES or size > KEPT_MAX_BYTES:
            raise TileRefused(
                "tile_keeps_too_much",
                f"A widget keeps at most {KEPT_MAX_NAMES} values and "
                f"{KEPT_MAX_BYTES // 1024} KB.",
            )
        saves[page] = {"number": number, "at": time.time()}
        last = bounded_log.newest(saves.items(), _KEPT_MAX_PAGES, at=lambda s: s[1].get("at"))
        tile["kept"] = {"values": values, "saves": dict(last)}
        _write_disk(data)
    return values


def find_tile(view_id: str, ref: str) -> DashboardTile | None:
    """The tile ``ref`` in ``view_id``, or None. The refresh path's lookup."""
    view = get_view(view_id)
    if view is None:
        return None
    for t in view.tiles:
        if t.ref == ref.strip():
            return t
    return None


def resolve_tile(view_id: str, ref: str, keep: bool) -> DashboardView:
    """Accept or remove an overlay tile.

    ``keep=True`` accepts an agent-proposed tile (flips ``added_by`` → ``user``, so it
    stops rendering as a proposal); ``keep=False`` removes it (dismiss a proposal, or
    unpin a user tile). Both are the human's decision — the agent only proposes.
    """
    ref = ref.strip()
    with record_files.locked(views_path()):
        data = _read_disk(strict=True)
        tiles = data["overlay"].get(view_id)
        if not isinstance(tiles, list):
            raise ViewNotFoundError(view_id)
        if keep:
            found = False
            for t in tiles:
                if isinstance(t, dict) and t.get("ref") == ref:
                    t["added_by"] = "user"
                    found = True
            if not found:
                raise ViewNotFoundError(f"{view_id}:{ref}")
        else:
            kept = [t for t in tiles if not (isinstance(t, dict) and t.get("ref") == ref)]
            if len(kept) == len(tiles):
                raise ViewNotFoundError(f"{view_id}:{ref}")
            refs = _refs(tiles)
            i = refs.index(ref)
            key = (views_path(), view_id, ref)
            _removed.pop(key, None)  # so that this one is the newest
            _removed[key] = _RemovedTile(
                record=tiles[i],
                before=refs[i - 1] if i else None,
                after=refs[i + 1] if i + 1 < len(refs) else None,
                index=i,
                at=time.monotonic(),
            )
            _forget_removed()
            data["overlay"][view_id] = kept
            _repack(kept)
        _write_disk(data)
    return get_view(view_id)  # type: ignore[return-value]


def _refs(tiles: list) -> list[str | None]:
    return [t.get("ref") if isinstance(t, dict) else None for t in tiles]


def _repack(tiles: list) -> None:
    """Number the tiles as they stand, so the flow layout has no gap and no place twice."""
    for i, t in enumerate(tiles):
        if isinstance(t, dict):
            t["order"] = i


def _forget_removed() -> None:
    """Drop the removed tiles that are too old to put back, and the oldest past the most."""
    now = time.monotonic()
    keys = list(_removed)
    for i, key in enumerate(keys):
        if i < len(keys) - _REMOVED_MAX or now - _removed[key].at > _REMOVED_FOR_SECS:
            del _removed[key]


def restore_tile(view_id: str, ref: str) -> None:
    """Undo the removal of a tile: its record goes back whole, with its size, how it refreshes and
    what its widget keeps. Nothing happens if the tile is there already.

    It goes back beside the tile it stood beside, since others may have come or gone meanwhile,
    and to its old number where neither neighbour is left.
    """
    ref = ref.strip()
    cap = _max_tiles()
    with record_files.locked(views_path()):
        data = _read_disk(strict=True)
        tiles = data["overlay"].get(view_id)
        if not isinstance(tiles, list):
            raise ViewNotFoundError(view_id)
        refs = _refs(tiles)
        if ref in refs:
            return
        _forget_removed()
        key = (views_path(), view_id, ref)
        gone = _removed.get(key)
        if gone is None:
            raise TileRefused(
                "tile_is_forgotten", "This can't be undone any more. Pin the widget again instead."
            )
        if len([t for t in tiles if isinstance(t, dict)]) >= cap:
            raise TileRefused(
                "view_is_full", f"At most {cap} widgets fit here. Remove another one first."
            )
        if gone.after is not None and gone.after in refs:
            place = refs.index(gone.after)
        elif gone.before is not None and gone.before in refs:
            place = refs.index(gone.before) + 1
        else:
            place = min(gone.index, len(tiles))
        tiles.insert(place, gone.record)
        _repack(tiles)
        _write_disk(data)
        del _removed[key]
