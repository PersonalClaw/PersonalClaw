"""The dashboard-as-views registry + agent-propose tool.

Covers the change's safety contract: the Overview preset is read-only, an EMPTY
registry renders exactly today's fixed core layout (byte-identical safety), a tile
carries a ref + size + order and NEVER a coordinate, pinning POSTs a tile, and the
``dashboard_tile_propose`` tool writes an ``added_by:agent`` row.

Isolation: every test binds an isolated home via ``PERSONALCLAW_HOME`` (the robust
lever — ``config_dir()`` reads the env var per call) AND monkeypatches the store's
imported ``config_dir`` symbol, so nothing touches the real ``~/.personalclaw``.
"""

from __future__ import annotations

import json
from dataclasses import fields

import pytest

from personalclaw.dashboard import views_store as store


@pytest.fixture(autouse=True)
def _isolate_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setattr("personalclaw.dashboard.views_store.config_dir", lambda: home)
    return home


# ── The Overview preset ───────────────────────────────────────────────────────


def test_overview_preset_exists_and_is_locked():
    views = store.load_views()
    overview = next(v for v in views if v.id == store.PRESET_OVERVIEW_ID)
    assert overview.preset is True
    assert overview.name == "Overview"


def test_empty_registry_renders_todays_core_layout_byte_identical():
    """The critical safety property: a fresh install's Overview = today's eight
    widgets in today's order, and NO artifact tiles. The registry is additive over
    the fixed layout — an empty store adds nothing."""
    overview = store.get_view(store.PRESET_OVERVIEW_ID)
    core_refs = [t.ref for t in overview.tiles]
    assert core_refs == list(store._OVERVIEW_CORE_REFS)
    # No artifact tiles on a fresh install — nothing overlaid.
    assert all(r.startswith("core:") for r in core_refs)
    # And these are exactly the eight hard-imported widgets in DashboardPage order.
    assert core_refs == [
        "core:hero-pulse",
        "core:action-center",
        "core:active-work",
        "core:tasks",
        "core:suggestions",
        "core:discover",
        "core:schedule",
        "core:system-health",
    ]


def test_preset_refuses_edit():
    with pytest.raises(store.PresetLockedError):
        store.update_view(store.PRESET_OVERVIEW_ID, {"name": "Renamed"})


def test_preset_refuses_delete():
    with pytest.raises(store.PresetLockedError):
        store.delete_view(store.PRESET_OVERVIEW_ID)


# ── The tile schema — refs + size + order, NEVER coordinates ────────────────────


def test_tile_has_no_coordinate_fields():
    """A tile is a ref + size + order + added_by + its refresh binding — the coordinate
    grid stays retired. `refresh` is a DATA seam, not a spatial one: it says where a tile's
    content comes from, never where the tile sits."""
    names = {f.name for f in fields(store.DashboardTile)}
    assert names == {"ref", "size", "order", "added_by", "refresh"}
    for banned in ("x", "y", "w", "h", "col", "row", "width", "height"):
        assert banned not in names
    refresh_names = {f.name for f in fields(store.TileRefresh)}
    assert refresh_names == {"mode", "ttl_secs", "skeleton", "data"}
    for banned in ("x", "y", "w", "h", "col", "row", "width", "height"):
        assert banned not in refresh_names


def test_pin_posts_an_artifact_tile_to_a_view():
    view = store.add_tile(store.PRESET_OVERVIEW_ID, "artifact:sales-board", size="l")
    tiles = [t for t in view.tiles if t.ref == "artifact:sales-board"]
    assert len(tiles) == 1
    assert tiles[0].size == "l"
    assert tiles[0].added_by == "user"
    # Persisted as overlay on disk — not folded into the locked core refs.
    disk = json.loads(store.views_path().read_text())
    assert disk["overlay"][store.PRESET_OVERVIEW_ID][0]["ref"] == "artifact:sales-board"
    assert "x" not in disk["overlay"][store.PRESET_OVERVIEW_ID][0]


def test_core_refs_cannot_be_pinned():
    """Only artifact:<slug> tiles are addable — first-party widgets stay hard imports."""
    with pytest.raises(ValueError):
        store.add_tile(store.PRESET_OVERVIEW_ID, "core:hero-pulse")


def test_pin_is_idempotent():
    store.add_tile(store.PRESET_OVERVIEW_ID, "artifact:board")
    store.add_tile(store.PRESET_OVERVIEW_ID, "artifact:board")
    overview = store.get_view(store.PRESET_OVERVIEW_ID)
    assert len([t for t in overview.tiles if t.ref == "artifact:board"]) == 1


def test_tile_cap_enforced(monkeypatch):
    monkeypatch.setattr(store, "_max_tiles", lambda: 2)
    store.add_tile(store.PRESET_OVERVIEW_ID, "artifact:a")
    store.add_tile(store.PRESET_OVERVIEW_ID, "artifact:b")
    with pytest.raises(ValueError):
        store.add_tile(store.PRESET_OVERVIEW_ID, "artifact:c")


# ── User views ──────────────────────────────────────────────────────────────


def test_create_update_delete_user_view():
    view = store.create_view("My Board", icon="LayoutGrid")
    assert not view.preset
    updated = store.update_view(view.id, {"name": "Renamed", "nav_pinned": True})
    assert updated.name == "Renamed" and updated.nav_pinned is True
    store.delete_view(view.id)
    assert store.get_view(view.id) is None


# ── Agent proposals: accept / dismiss ───────────────────────────────────────


def test_proposed_tile_carries_added_by_agent():
    store.add_tile(store.PRESET_OVERVIEW_ID, "artifact:proposed", added_by="agent")
    overview = store.get_view(store.PRESET_OVERVIEW_ID)
    proposed = next(t for t in overview.tiles if t.ref == "artifact:proposed")
    assert proposed.added_by == "agent"


def test_accept_flips_proposal_to_user():
    store.add_tile(store.PRESET_OVERVIEW_ID, "artifact:p", added_by="agent")
    store.resolve_tile(store.PRESET_OVERVIEW_ID, "artifact:p", keep=True)
    overview = store.get_view(store.PRESET_OVERVIEW_ID)
    tile = next(t for t in overview.tiles if t.ref == "artifact:p")
    assert tile.added_by == "user"


def test_dismiss_removes_the_tile():
    store.add_tile(store.PRESET_OVERVIEW_ID, "artifact:p", added_by="agent")
    store.resolve_tile(store.PRESET_OVERVIEW_ID, "artifact:p", keep=False)
    overview = store.get_view(store.PRESET_OVERVIEW_ID)
    assert not any(t.ref == "artifact:p" for t in overview.tiles)


# ── What a pinned widget keeps ──────────────────────────────────────────────


def _pin(ref: str = "artifact:clock", added_by: str = "user") -> tuple[str, str]:
    store.add_tile(store.PRESET_OVERVIEW_ID, ref, added_by=added_by)
    return store.PRESET_OVERVIEW_ID, ref


# closest: test_pin_posts_an_artifact_tile_to_a_view; not extended because it saves nothing
def test_what_a_widget_keeps_is_read_back_from_the_file_and_no_list_carries_it():
    tile = _pin()
    assert store.kept_tile_values(*tile) == {}
    store.keep_tile_values(*tile, {"cities": '["Tokyo"]', "24h": "on"}, page="a", number=1)
    # The store holds nothing in memory, so this read is the one a restarted gateway makes.
    assert store.kept_tile_values(*tile) == {"cities": '["Tokyo"]', "24h": "on"}
    assert "Tokyo" not in json.dumps(store.list_views())


# closest: the test above; not extended because it has one page and one save
def test_two_open_pages_each_keep_what_the_other_changed():
    tile = _pin()
    store.keep_tile_values(*tile, {"milk": "", "eggs": ""}, page="laptop", number=1)
    store.keep_tile_values(*tile, {"milk": "done"}, page="phone", number=1)
    store.keep_tile_values(*tile, {"eggs": "done"}, page="laptop", number=2)
    assert store.kept_tile_values(*tile) == {"milk": "done", "eggs": "done"}
    # The same name in both: the later save wins, whichever page it is from.
    store.keep_tile_values(*tile, {"milk": "two pints"}, page="laptop", number=3)
    store.keep_tile_values(*tile, {"milk": None}, page="phone", number=2)
    assert store.kept_tile_values(*tile) == {"eggs": "done"}


# closest: test_two_open_pages_each_keep_what_the_other_changed; its saves all arrive in order
def test_an_old_save_that_arrives_late_changes_nothing():
    tile = _pin()
    store.keep_tile_values(*tile, {"note": "new"}, page="laptop", number=2)
    late = store.keep_tile_values(*tile, {"note": "old", "x": "1"}, page="laptop", number=1)
    assert late == store.kept_tile_values(*tile) == {"note": "new"}
    # Its number says nothing about another page's saves.
    store.keep_tile_values(*tile, {"note": "phone's"}, page="phone", number=1)
    assert store.kept_tile_values(*tile) == {"note": "phone's"}


# closest: test_dismiss_removes_the_tile; not extended because it is about a proposal
def test_removing_the_tile_drops_what_it_kept_and_a_refresh_does_not():
    tile = _pin()
    store.keep_tile_values(*tile, {"note": "mine"}, page="a", number=1)
    store.set_tile_refresh(*tile, {"mode": "ttl", "ttl_secs": 60})
    assert store.kept_tile_values(*tile) == {"note": "mine"}
    store.resolve_tile(*tile, keep=False)
    with pytest.raises(store.ViewNotFoundError):
        store.keep_tile_values(*tile, {"note": "again"}, page="a", number=2)
    _pin()
    assert store.kept_tile_values(*tile) == {}


# closest: test_accept_flips_proposal_to_user; not extended because it saves nothing
def test_a_proposal_keeps_nothing_until_it_is_accepted():
    tile = _pin(added_by="agent")
    with pytest.raises(store.TileRefused) as refused:
        store.keep_tile_values(*tile, {"note": "x"}, page="a", number=1)
    assert refused.value.code == "tile_is_a_proposal"
    store.resolve_tile(*tile, keep=True)
    store.keep_tile_values(*tile, {"note": "x"}, page="a", number=1)
    assert store.kept_tile_values(*tile) == {"note": "x"}


# closest: test_pin_is_idempotent; not extended because the second pin there is the person's own
def test_an_agents_proposal_of_a_kept_widget_changes_neither_it_nor_what_it_keeps():
    tile = _pin()
    store.keep_tile_values(*tile, {"note": "mine"}, page="a", number=1)
    _pin(added_by="agent")
    assert store.find_tile(*tile).added_by == "user"
    assert store.kept_tile_values(*tile) == {"note": "mine"}


# closest: test_removing_the_tile_drops_what_it_kept_and_a_refresh_does_not; it pins no neighbours
def test_an_undo_puts_a_removed_tile_back_whole():
    refs = [_pin(f"artifact:{name}")[1] for name in "abc"]
    tile = (store.PRESET_OVERVIEW_ID, "artifact:b")
    store.set_tile_refresh(*tile, {"mode": "ttl", "ttl_secs": 60})
    store.keep_tile_values(*tile, {"note": "mine"}, page="laptop", number=3)
    before = store.find_tile(*tile)
    for ref in refs:  # the first, the middle one and the last
        store.resolve_tile(store.PRESET_OVERVIEW_ID, ref, keep=False)
        assert ("mine" in store.views_path().read_text()) is (ref != tile[1])
        store.restore_tile(store.PRESET_OVERVIEW_ID, ref)
        assert _pinned() == refs
    assert store.find_tile(*tile) == before
    # An old save of the page it was removed from still changes nothing.
    store.keep_tile_values(*tile, {"note": "old"}, page="laptop", number=2)
    assert store.kept_tile_values(*tile) == {"note": "mine"}


def _pinned() -> list[str]:
    view = store.get_view(store.PRESET_OVERVIEW_ID)
    return [t.ref for t in view.tiles if t.ref.startswith("artifact:")]


# closest: the test above; nothing else changes on Home there between the removal and the Undo
@pytest.mark.parametrize(
    "removed, added, restored, expected",
    [
        ("ba", "", "b", "bcd"),  # its old number would put it after c
        ("bc", "", "b", "abd"),
        ("bac", "", "b", "db"),  # no neighbour left: its old number
        ("b", "e", "b", "abcde"),
        ("bc", "", "bc", "abcd"),
        ("bc", "", "cb", "abcd"),
    ],
)
def test_an_undo_finds_the_place_by_its_neighbours(removed, added, restored, expected):
    for name in "abcd":
        _pin(f"artifact:{name}")
    for name in removed:
        store.resolve_tile(store.PRESET_OVERVIEW_ID, f"artifact:{name}", keep=False)
    for name in added:
        _pin(f"artifact:{name}")
    for name in restored:
        store.restore_tile(store.PRESET_OVERVIEW_ID, f"artifact:{name}")
    assert _pinned() == [f"artifact:{name}" for name in expected]


# closest: test_pin_is_idempotent; not extended because it removes nothing
def test_an_undo_leaves_a_widget_that_was_pinned_again_alone():
    tile = _pin()
    store.keep_tile_values(*tile, {"note": "before"}, page="a", number=1)
    store.resolve_tile(*tile, keep=False)
    _pin()
    store.keep_tile_values(*tile, {"note": "since"}, page="b", number=1)
    store.restore_tile(*tile)
    assert _pinned() == [tile[1]]
    assert store.kept_tile_values(*tile) == {"note": "since"}


def _remove_eight_others():
    for i in range(8):
        store.resolve_tile(*_pin(f"artifact:other-{i}"), keep=False)


def _let_time_pass():
    for gone in store._removed.values():
        gone.at -= store._REMOVED_FOR_SECS + 1


# closest: test_an_undo_puts_a_removed_tile_back_whole; it is in time there
@pytest.mark.parametrize(
    "then",
    [_let_time_pass, _remove_eight_others, lambda: store._removed.clear()],
    ids=["too long ago", "eight removed since", "the gateway restarted"],
)
def test_an_undo_that_comes_too_late_says_so_and_changes_nothing(then):
    tile = _pin()
    store.resolve_tile(*tile, keep=False)
    then()
    before = store.views_path().read_text()
    with pytest.raises(store.TileRefused) as refused:
        store.restore_tile(*tile)
    assert refused.value.code == "tile_is_forgotten"
    assert store.views_path().read_text() == before
    assert not any(key[1:] == tile for key in store._removed), "its text is let go"


# closest: test_tile_cap_enforced; it is about a new pin
def test_an_undo_waits_for_room_and_needs_its_view(monkeypatch):
    monkeypatch.setattr(store, "_max_tiles", lambda: 1)
    tile = _pin()
    store.resolve_tile(*tile, keep=False)
    other = _pin("artifact:other")
    with pytest.raises(store.TileRefused) as refused:
        store.restore_tile(*tile)
    assert refused.value.code == "view_is_full"
    store.resolve_tile(*other, keep=False)
    store.restore_tile(*tile)
    assert _pinned() == [tile[1]]

    view = store.create_view("Mine")
    store.add_tile(view.id, tile[1])
    store.resolve_tile(view.id, tile[1], keep=False)
    store.delete_view(view.id)
    with pytest.raises(store.ViewNotFoundError):
        store.restore_tile(view.id, tile[1])


# closest: test_tile_cap_enforced; it bounds the tiles of a view, not what one of them keeps
@pytest.mark.parametrize(
    "too_much",
    [
        {f"n{i}": "" for i in range(store.KEPT_MAX_NAMES)},
        {"long": "x" * store.KEPT_MAX_BYTES},
        # Two bytes a letter: half as many letters as the limit has bytes.
        {"long": "é" * (store.KEPT_MAX_BYTES // 2)},
    ],
    ids=["names", "length", "bytes"],
)
def test_a_save_past_the_limit_is_refused_whole(too_much):
    tile = _pin()
    store.keep_tile_values(*tile, {"note": "mine"}, page="a", number=1)
    with pytest.raises(store.TileRefused) as refused:
        store.keep_tile_values(*tile, too_much, page="a", number=2)
    assert refused.value.code == "tile_keeps_too_much"
    assert store.kept_tile_values(*tile) == {"note": "mine"}


# closest: the test above; it is past the limit, and this is right at it
def test_a_tile_can_be_filled_to_the_limit_as_the_page_counts_it():
    # As `JSON.stringify` writes it: no space, and a letter outside ASCII as its own bytes. A
    # count that writes those as six letters each would refuse what the page let through.
    tile = _pin()
    full = "é" * ((store.KEPT_MAX_BYTES - len('{"note":""}')) // 2)
    store.keep_tile_values(*tile, {"note": full}, page="a", number=1)
    assert store.kept_tile_values(*tile) == {"note": full}
    # Half of a pair that a script cut in two is still text, and is counted, not an error.
    store.keep_tile_values(*tile, {"note": "\ud83d"}, page="a", number=2)
    assert store.kept_tile_values(*tile) == {"note": "\ud83d"}


# closest: test_an_old_save_that_arrives_late_changes_nothing; it has two pages, which both fit
def test_the_record_remembers_the_last_pages_that_saved_and_no_more():
    tile = _pin()
    pages = [f"page-{i}" for i in range(9)]
    for i, page in enumerate(pages):
        store.keep_tile_values(*tile, {"note": str(i)}, page=page, number=1)
    store.keep_tile_values(*tile, {"note": "again"}, page=pages[1], number=2)
    disk = json.loads(store.views_path().read_text())
    record = disk["overlay"][store.PRESET_OVERVIEW_ID][0]["kept"]
    # The eight that saved last, newest last: page-1 again, and page-0 long gone.
    numbers = [(page, save["number"]) for page, save in record["saves"].items()]
    assert numbers == [*((p, 1) for p in pages[2:]), (pages[1], 2)]
    assert record["values"] == {"note": "again"}


# closest: the test above; its record stands in the order the saves came in
def test_the_pages_that_saved_last_stay_in_a_record_that_a_sync_sorted():
    tile = _pin()
    # Named so that the first to save is the last by name.
    pages = [f"page-{i}" for i in range(9, 1, -1)]
    for page in pages:
        store.keep_tile_values(*tile, {"note": page}, page=page, number=1)
    # What a sync writes: the same record, its keys sorted.
    disk = json.loads(store.views_path().read_text())
    store.views_path().write_text(json.dumps(disk, sort_keys=True))
    store.keep_tile_values(*tile, {"note": "mine"}, page="new", number=1)
    disk = json.loads(store.views_path().read_text())
    record = disk["overlay"][store.PRESET_OVERVIEW_ID][0]["kept"]
    assert set(record["saves"]) == {*pages[1:], "new"}


# closest: the first test of this section; its file is whole
def test_a_damaged_value_costs_only_itself_and_an_unreadable_file_is_never_nothing_kept():
    from personalclaw import record_files

    tile = _pin()
    store.keep_tile_values(*tile, {"note": "mine", "bad": "x"}, page="a", number=1)
    disk = json.loads(store.views_path().read_text())
    disk["overlay"][store.PRESET_OVERVIEW_ID][0]["kept"]["values"]["bad"] = 7
    store.views_path().write_text(json.dumps(disk))
    assert store.kept_tile_values(*tile) == {"note": "mine"}

    store.views_path().write_text("{ not json")
    with pytest.raises(record_files.Unreadable):
        store.kept_tile_values(*tile)
    with pytest.raises(record_files.Unreadable):
        store.keep_tile_values(*tile, {"note": "new"}, page="a", number=2)
    with pytest.raises(record_files.Unreadable):
        store.restore_tile(*tile)
    assert store.views_path().read_text() == "{ not json"


# ── The dashboard_tile_propose tool ─────────────────────────────────────────


def test_tile_propose_tool_writes_agent_row():
    from personalclaw import mcp_core

    out = mcp_core._call_tool("dashboard_tile_propose", {"slug": "live-board", "size": "full"})
    assert "accept/dismiss chip" in out
    overview = store.get_view(store.PRESET_OVERVIEW_ID)
    tile = next(t for t in overview.tiles if t.ref == "artifact:live-board")
    assert tile.added_by == "agent"
    assert tile.size == "full"


def test_tile_propose_tool_is_registered():
    from personalclaw import mcp_core

    assert "dashboard_tile_propose" in [t["name"] for t in mcp_core._list_tools()]


# ── HTTP boundary: /api/dashboard/views CRUD (presets read-only) ────────────


def _run(coro):
    import asyncio

    return asyncio.new_event_loop().run_until_complete(coro)


def _req(method, path, *, match=None, body=None):
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    request = make_mocked_request(method, path, match_info=match or {}, app=web.Application())

    # The handlers read the body via ``await request.json()``; inject it directly
    # rather than plumbing a payload stream (which needs a live protocol).
    async def _json():
        return body or {}

    request.json = _json  # type: ignore[method-assign]
    return request


def _body(resp):
    import json as _json

    return _json.loads(resp.body.decode())


def test_route_lists_views_with_overview_preset():
    from personalclaw.dashboard.handlers import views as H

    resp = _run(H.api_dashboard_views(_req("GET", "/api/dashboard/views")))
    assert resp.status == 200
    ids = [v["id"] for v in _body(resp)["views"]]
    assert "overview" in ids


def test_route_refuses_preset_edit_with_403():
    from personalclaw.dashboard.handlers import views as H

    resp = _run(
        H.api_dashboard_view_detail(
            _req(
                "PUT",
                "/api/dashboard/views/overview",
                match={"view_id": "overview"},
                body={"name": "X"},
            )
        )
    )
    assert resp.status == 403


def test_route_refuses_preset_delete_with_403():
    from personalclaw.dashboard.handlers import views as H

    resp = _run(
        H.api_dashboard_view_detail(
            _req("DELETE", "/api/dashboard/views/overview", match={"view_id": "overview"})
        )
    )
    assert resp.status == 403


def test_route_pins_a_tile():
    from personalclaw.dashboard.handlers import views as H

    resp = _run(
        H.api_dashboard_view_tiles(
            _req(
                "POST",
                "/api/dashboard/views/overview/tiles",
                match={"view_id": "overview"},
                body={"slug": "board", "size": "l"},
            )
        )
    )
    assert resp.status == 201
    refs = [t["ref"] for t in _body(resp)["view"]["tiles"]]
    assert "artifact:board" in refs


def _kept(method="GET", *, ref="artifact:clock", body=None):
    from personalclaw.dashboard.handlers import views as H

    path = "/api/dashboard/widget-state/overview"
    request = _req(
        method,
        f"{path}?ref={ref}" if method == "GET" else path,
        match={"view_id": "overview"},
        body=body,
    )
    resp = _run(H.api_dashboard_view_tile_kept(request))
    return resp.status, _body(resp)


# closest: test_route_pins_a_tile; not extended because it is another route's
def test_route_saves_and_reads_what_a_widget_keeps():
    _pin()
    save = {"ref": "artifact:clock", "changes": {"cities": "Tokyo"}, "page": "a", "number": 1}
    assert _kept("PUT", body=save) == (200, {"kept": {"cities": "Tokyo"}})
    assert _kept() == (200, {"kept": {"cities": "Tokyo"}})
    gone = {**save, "changes": {"cities": None}, "number": 2}
    assert _kept("PUT", body=gone) == (200, {"kept": {}})


# closest: test_route_saves_and_reads_what_a_widget_keeps; it removes nothing
def test_routes_remove_a_tile_and_undo_it_without_sending_what_it_keeps():
    from personalclaw.dashboard.handlers import views as H

    tile = _pin()
    store.keep_tile_values(*tile, {"note": "mine"}, page="a", number=1)

    def post(handler, path, body):
        resp = _run(handler(_req("POST", path, match={"view_id": tile[0]}, body=body)))
        assert "mine" not in resp.body.decode()
        return resp.status, _body(resp)

    # An app can be given this one, so it never answers with a person's text.
    resolve = (H.api_dashboard_view_tile_resolve, "/api/dashboard/views/overview/tiles/resolve")
    assert post(*resolve, {"ref": tile[1], "keep": False})[0] == 200
    restore = (H.api_dashboard_view_tile_restore, "/api/dashboard/widget-state/overview/restore")
    for _twice in range(2):
        assert post(*restore, {"ref": tile[1]}) == (200, {"ok": True})
    assert _kept() == (200, {"kept": {"note": "mine"}})
    status, body = post(*restore, {"ref": "artifact:never-removed"})
    assert (status, body["error"]["code"]) == (409, "tile_is_forgotten")


# closest: test_route_refuses_preset_edit_with_403; it has one refusal of another route
def test_route_refuses_a_save_it_cannot_take(subtests):
    _pin()
    _pin("artifact:proposed", added_by="agent")
    save = {"ref": "artifact:clock", "changes": {"a": "1"}, "page": "p", "number": 1}
    for wrong, status, code in [
        ({"ref": ""}, 400, "tile_ref_required"),
        ({"changes": ["a"]}, 400, "tile_changes_invalid"),
        ({"changes": {"a": 1}}, 400, "tile_changes_invalid"),
        ({"number": 0}, 400, "tile_changes_invalid"),
        ({"number": True}, 400, "tile_changes_invalid"),
        ({"page": "p" * 65}, 400, "tile_changes_invalid"),
        ({"ref": "artifact:unpinned"}, 404, "tile_not_found"),
        ({"ref": "artifact:proposed"}, 409, "tile_is_a_proposal"),
        ({"changes": {"a": "x" * store.KEPT_MAX_BYTES}}, 409, "tile_keeps_too_much"),
    ]:
        with subtests.test(wrong=str(wrong)[:60]):
            answered, body = _kept("PUT", body={**save, **wrong})
            assert (answered, body["error"]["code"]) == (status, code)
    assert _kept() == (200, {"kept": {}})
    assert _kept(ref="artifact:unpinned")[0] == 404
