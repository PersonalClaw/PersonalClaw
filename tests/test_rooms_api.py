"""The room HTTP surface (`handlers/rooms.py`).

The store is tested directly in `test_rooms_store.py`; these are the rails for what only
the HTTP layer can get wrong:

* the `rooms.enabled` kill switch covering the READS too, not just the writes;
* the stable error envelope, so every refusal the store can raise has a registry row and a
  sensible status rather than a 500;
* each door reaching its own handler in the gateway's route table, since `/api/rooms/{room_id}`
  taking a sibling sub-path's request is the failure `/api/channels/trust` already shipped once;
* the app-scoped refusal, which is inherited from `APP_SCOPED_PREFIXES` rather than coded
  here, and is therefore exactly the kind of property that silently stops being true.
"""

from __future__ import annotations

import asyncio
import json
import pathlib

import pytest
from aiohttp.test_utils import make_mocked_request

from personalclaw.dashboard.handlers import rooms as h
from personalclaw.rooms import store

pytestmark = [pytest.mark.security, pytest.mark.quick]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Point config_dir and the home env at tmp_path (the real home is never touched)."""
    import personalclaw.config.loader as cfg

    monkeypatch.setattr(cfg, "config_dir", lambda: tmp_path)
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    yield tmp_path


@pytest.fixture
def cfg(monkeypatch):
    """A config with rooms ON and two configured agent bindings."""
    from personalclaw.config.loader import AgentProfile, AppConfig

    conf = AppConfig()
    conf.rooms.enabled = True
    conf.agents = {"analyst": AgentProfile(), "skeptic": AgentProfile()}
    monkeypatch.setattr(AppConfig, "load", classmethod(lambda cls, *a, **k: conf))
    return conf


def _body(response):
    return json.loads(response.body.decode("utf-8"))


def _json_request(method, path, payload=None, **match_info):
    """A mocked request whose `.json()` returns *payload*.

    `make_mocked_request` gives no body, so `json_object_body` is fed through the payload
    attribute the aiohttp request reads — the same shape the other handler tests use.
    """
    req = make_mocked_request(method, path, match_info=match_info or {})

    async def _json():
        if payload is None:
            raise ValueError("no body")
        return payload

    req.json = _json  # type: ignore[method-assign]
    return req


def _create(title="Pricing debate"):
    return asyncio.run(h.api_rooms_create(_json_request("POST", "/api/rooms", {"title": title})))


def _list(query=""):
    return asyncio.run(h.api_rooms_list(make_mocked_request("GET", f"/api/rooms{query}")))


def _get(room_id):
    return asyncio.run(
        h.api_room_get(_json_request("GET", f"/api/rooms/{room_id}", room_id=room_id))
    )


def _add_member(room_id, payload):
    return asyncio.run(
        h.api_room_member_add(
            _json_request("POST", f"/api/rooms/{room_id}/members", payload, room_id=room_id)
        )
    )


def _post_message(room_id, payload):
    return asyncio.run(
        h.api_room_message_post(
            _json_request("POST", f"/api/rooms/{room_id}/messages", payload, room_id=room_id)
        )
    )


# ── the kill switch ─────────────────────────────────────────────────────────


def test_the_list_answers_off_while_rooms_is_disabled(monkeypatch):
    """The chat page asks for the list on every visit, and off is the shipped default, so the
    list answers the decided ``{"enabled": false}`` — the flag alone, and no ``rooms: []``
    beside it, which would read as "you have no rooms" to a client that skips the flag. As a 403
    it logged a failed request on every chat visit of a default install."""
    from personalclaw.config.loader import AppConfig

    conf = AppConfig()
    assert conf.rooms.enabled is False, "the shipped default"
    monkeypatch.setattr(AppConfig, "load", classmethod(lambda cls, *a, **k: conf))

    response = _list()
    assert response.status == 200
    assert _body(response) == {"enabled": False}


def test_every_other_route_refuses_while_rooms_is_disabled(monkeypatch):
    """`rooms.enabled=false` means OFF, reads of a room included — not "off for writes only"."""
    from personalclaw.config.loader import AppConfig

    conf = AppConfig()
    assert conf.rooms.enabled is False, "the shipped default"
    monkeypatch.setattr(AppConfig, "load", classmethod(lambda cls, *a, **k: conf))

    for response in (
        _create(),
        _get("anything"),
        _add_member("anything", {"name": "analyst"}),
        _post_message("anything", {"content": "hi"}),
        asyncio.run(
            h.api_room_archive(_json_request("POST", "/api/rooms/x/archive", None, room_id="x"))
        ),
        asyncio.run(
            h.api_room_export(
                make_mocked_request("GET", "/api/rooms/x/export", match_info={"room_id": "x"})
            )
        ),
        # The budget PATCH. In this loop rather than in its own section, because "the kill
        # switch covers every route" is a claim about the SET of routes — a new one exempted by
        # omission is exactly how that claim stops being true.
        asyncio.run(
            h.api_room_update(
                _json_request("PATCH", "/api/rooms/x", {"round_budget": 3}, room_id="x")
            )
        ),
        # Continuing an interrupted room RUNS a round, so it is the last route that may be
        # exempted by omission.
        asyncio.run(
            h.api_room_continue(_json_request("POST", "/api/rooms/x/continue", None, room_id="x"))
        ),
    ):
        assert response.status == 403
        assert _body(response)["error"]["code"] == "rooms_disabled"


def test_a_disabled_feature_writes_nothing_to_disk(tmp_path, monkeypatch):
    from personalclaw.config.loader import AppConfig

    monkeypatch.setattr(AppConfig, "load", classmethod(lambda cls, *a, **k: AppConfig()))
    _create()
    assert not (tmp_path / "rooms").exists()


# ── the happy path, drivable before any UI exists ──────────────────────────


def test_a_room_is_fully_drivable_over_the_api(cfg, tmp_path):
    """A room works end to end with nothing but HTTP calls."""
    created = _create("Pricing debate")
    assert created.status == 201
    room_id = _body(created)["room"]["id"]

    listed = _body(_list())["rooms"]
    assert [r["id"] for r in listed] == [room_id]
    assert listed[0]["effective_round_budget"] == 6, "the resolved budget, not the declared 0"

    assert _add_member(room_id, {"name": "analyst", "role_blurb": "numbers"}).status == 201
    assert _add_member(room_id, {"name": "skeptic", "listen_policy": "mention"}).status == 201

    posted = _post_message(room_id, {"content": "what should we charge?"})
    assert posted.status == 201
    assert _body(posted)["messages"][0]["content"] == "what should we charge?"

    fetched = _body(_get(room_id))
    assert [m["name"] for m in fetched["room"]["members"]] == ["analyst", "skeptic"]
    assert [m["listen_policy"] for m in fetched["room"]["members"]] == ["all", "mention"]
    assert len(fetched["messages"]) == 1

    # And it is on disk under the home, at the declared path.
    assert (tmp_path / "rooms" / room_id / "transcript.jsonl").exists()

    removed = asyncio.run(
        h.api_room_member_remove(
            make_mocked_request(
                "DELETE",
                f"/api/rooms/{room_id}/members/skeptic",
                match_info={"room_id": room_id, "name": "skeptic"},
            )
        )
    )
    assert [m["name"] for m in _body(removed)["room"]["members"]] == ["analyst"]

    archived = asyncio.run(
        h.api_room_archive(
            _json_request("POST", f"/api/rooms/{room_id}/archive", None, room_id=room_id)
        )
    )
    assert _body(archived)["room"]["archived"] is True
    assert _body(_list())["rooms"] == []
    assert [r["id"] for r in _body(_list("?archived=1"))["rooms"]] == [room_id]


def test_export_answers_both_formats_and_refuses_a_third(cfg):
    room_id = _body(_create("Exportable"))["room"]["id"]
    _post_message(room_id, {"content": "hello room"})

    def _export(fmt):
        return asyncio.run(
            h.api_room_export(
                make_mocked_request(
                    "GET",
                    f"/api/rooms/{room_id}/export?format={fmt}",
                    match_info={"room_id": room_id},
                )
            )
        )

    md = _export("md")
    assert md.status == 200 and md.content_type == "text/markdown"
    assert "hello room" in md.text

    as_json = _export("json")
    assert as_json.content_type == "application/json"
    assert json.loads(as_json.text)["messages"][0]["content"] == "hello room"

    bad = _export("pdf")
    assert bad.status == 400
    assert _body(bad)["error"]["code"] == "room_export_format_invalid"


def _export_room(room_id, fmt):
    return asyncio.run(
        h.api_room_export(
            make_mocked_request(
                "GET",
                f"/api/rooms/{room_id}/export?format={fmt}",
                match_info={"room_id": room_id},
            )
        )
    )


def test_the_room_export_is_a_download_named_for_the_room(cfg):
    """It was served inline, so the tab navigated to raw Markdown and the app was gone."""
    from personalclaw.dashboard import session_export as se

    room_id = _body(_create("Is the live demo worth it?"))["room"]["id"]
    for fmt in ("md", "json"):
        response = _export_room(room_id, fmt)
        disposition = response.headers["Content-Disposition"]
        assert disposition.startswith("attachment;")
        assert se.export_filename("Is the live demo worth it?", room_id, fmt) in disposition
        assert response.headers["Content-Length"] == str(len(response.body))


def test_the_room_export_names_each_member_it_quotes(cfg):
    room_id = _body(_create("Crash demo"))["room"]["id"]
    assert _add_member(room_id, {"name": "analyst", "role_blurb": "numbers"}).status == 201
    store.append_message(room_id, role="user", content="should we?")
    store.append_message(room_id, role="assistant", content="Yes.", speaker="analyst")

    markdown = _export_room(room_id, "md").text
    assert "## analyst — numbers" in markdown
    assert "## Assistant" not in markdown
    as_json = json.loads(_export_room(room_id, "json").text)
    assert as_json["messages"][1]["speaker"] == "analyst"


def _same_instant(exported: str, stored: str) -> bool:
    """The export states a stored naive local time WITH its offset; both name one instant.

    To the second: the Markdown a person reads drops the microseconds the JSON keeps.
    """
    from datetime import datetime

    exported_at = datetime.fromisoformat(exported)
    assert exported_at.tzinfo is not None, f"no offset on {exported!r}"
    stored_at = datetime.fromisoformat(stored).astimezone()
    return abs((exported_at - stored_at).total_seconds()) < 1


def test_both_export_formats_report_the_ROOMs_creation_time(cfg):
    """The two surfaces disagreed about the same room in the same request cycle.

    `export_payload` handed the renderer the transcript log's metadata, whose `created_at` is
    stamped when the log is lazily created on the first message write. So the export claimed
    the room was created when someone first spoke in it, while `GET /api/rooms/{id}` — read
    here as the positive control, on the same gateway in the same cycle — returned the real
    value. That control is what makes this a data defect rather than an instrument artifact.
    """
    created = _body(_create("Exportable"))["room"]
    room_id = created["id"]
    _post_message(room_id, {"content": "hello room"})

    assert _body(_get(room_id))["room"]["created_at"] == created["created_at"]

    exported = json.loads(_export_room(room_id, "json").text)["created_at"]
    assert _same_instant(exported, created["created_at"])
    markdown = _export_room(room_id, "md").text
    row = next(line for line in markdown.splitlines() if line.startswith("- **Created:** "))
    assert _same_instant(row.removeprefix("- **Created:** "), created["created_at"])


def test_a_room_nobody_has_spoken_in_still_exports_a_created_at_and_its_header_row(cfg):
    """No transcript exists yet, so the metadata line is `{}` — which exported `created_at: ""`.

    The markdown header went straight from the title to `**Messages:** 0` with no `Created:`
    row at all, because `render_markdown` emits that row only when `meta` supplies the key.
    Both halves are asserted: the JSON value is real (not `""`) and the markdown row is back.
    """
    created = _body(_create("Silent"))["room"]
    room_id = created["id"]

    as_json = json.loads(_export_room(room_id, "json").text)
    assert as_json["messages"] == []
    assert as_json["created_at"] != "" and _same_instant(
        as_json["created_at"], created["created_at"]
    )

    markdown = _export_room(room_id, "md").text
    row = next(line for line in markdown.splitlines() if line.startswith("- **Created:** "))
    assert _same_instant(row.removeprefix("- **Created:** "), created["created_at"])
    assert "- **Messages:** 0" in markdown


# ── refusals: the envelope and the status ──────────────────────────────────


def test_an_unknown_room_is_a_404_in_the_stable_envelope(cfg):
    response = _get("no-such-room")
    assert response.status == 404
    assert _body(response)["error"]["code"] == "room_not_found"
    assert _body(response)["error"]["message"]


def test_a_ghost_room_cannot_export_as_an_empty_transcript(cfg):
    """A sub-resource read on a non-existent parent must 404, not render nothing.

    This is the ghost-parent/real-empty ambiguity `test_subresource_read_census.py` exists
    to catch, and the reason `/api/rooms/{room_id}/export` is listed in its site baseline,
    `subresource-reads.sites.jsonl`, rather than needing its own pair in the parent-validation
    suite: the claim is that `require_room` resolves the parent first, and this is that claim
    asserted.
    """
    response = asyncio.run(
        h.api_room_export(
            make_mocked_request("GET", "/api/rooms/ghost/export", match_info={"room_id": "ghost"})
        )
    )
    assert response.status == 404
    assert _body(response)["error"]["code"] == "room_not_found"


def test_a_member_naming_an_unconfigured_binding_is_refused(cfg):
    room_id = _body(_create("Closed door"))["room"]["id"]
    response = _add_member(room_id, {"name": "nobody"})
    assert response.status == 400
    assert _body(response)["error"]["code"] == "room_member_unknown_agent"
    assert _body(_get(room_id))["room"]["members"] == []


def test_a_bad_listen_policy_is_refused(cfg):
    room_id = _body(_create("Policy"))["room"]["id"]
    response = _add_member(room_id, {"name": "analyst", "listen_policy": "whisper"})
    assert response.status == 400
    assert _body(response)["error"]["code"] == "room_invalid_listen_policy"


def test_a_duplicate_member_is_a_conflict(cfg):
    room_id = _body(_create("Dupe"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})
    response = _add_member(room_id, {"name": "analyst"})
    assert response.status == 409
    assert _body(response)["error"]["code"] == "room_member_exists"


def test_a_missing_title_is_refused_by_the_shared_validator(cfg):
    response = asyncio.run(h.api_rooms_create(_json_request("POST", "/api/rooms", {})))
    assert response.status == 400
    assert "error" in _body(response)


def test_an_unreadable_index_is_a_503_not_a_500(cfg, tmp_path):
    """Fail closed with a real code: the state is unavailable, not the request invalid."""
    rooms_dir = tmp_path / "rooms"
    rooms_dir.mkdir(parents=True, exist_ok=True)
    (rooms_dir / "index.json").write_text("{ broken", encoding="utf-8")

    response = _get("anything")
    assert response.status == 503
    assert _body(response)["error"]["code"] == "room_state_unreadable"


def test_a_removal_answers_what_happened_even_beside_an_unreadable_cursor_sidecar(cfg, tmp_path):
    """🔴 The WIP removed the member, THEN failed closed on the cursor sidecar: the route answered
    503 for a removal that had already happened. A removal now writes the roster alone, so its
    answer is its outcome."""
    room_id = _body(_create("Departure"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})
    _add_member(room_id, {"name": "skeptic"})
    sidecar = tmp_path / "rooms" / room_id / "cursors.json"
    sidecar.write_text("{not json", encoding="utf-8")

    response = asyncio.run(
        h.api_room_member_remove(
            _json_request(
                "DELETE", f"/api/rooms/{room_id}/members/skeptic", room_id=room_id, name="skeptic"
            )
        )
    )

    assert response.status == 200, _body(response)
    assert [m["name"] for m in _body(response)["room"]["members"]] == ["analyst"]
    assert [m.name for m in store.require_room(room_id).members] == ["analyst"], "persisted"
    assert sidecar.read_text(encoding="utf-8") == "{not json", "and the evidence is untouched"


def test_the_human_cannot_forge_a_members_words(cfg):
    """The message route takes no speaker, so a caller cannot author as a member.

    The transcript is what every other member reads as that member's position, so a
    forgeable speaker would be a trust failure rather than a data-quality one.
    """
    from personalclaw.history import speaker_of

    room_id = _body(_create("Forgery"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})
    _post_message(room_id, {"content": "I am the analyst", "speaker": "analyst"})

    messages = store.read_messages(room_id)
    assert [speaker_of(m) for m in messages] == [""], "the extra field is ignored, not honoured"


# ── the inherited properties, asserted rather than re-implemented ──────────


#: The modules that can raise a ``RoomError``. Enumerated so a new one is a deliberate
#: edit here rather than a code the rails below silently stop covering — `turn.py` was
#: already outside the first version of this census.
_RAISING_MODULES = (
    "personalclaw.rooms.store",
    "personalclaw.rooms.turn",
    "personalclaw.rooms.posture",
    "personalclaw.rooms.cursors",
    h.__name__,
)


def _raised_room_error_codes() -> set[str]:
    """Every wire code a ``RoomError`` is raised with, read from the source by AST.

    AST rather than a regex: the raises are split across one, two and three lines, and the
    regex this replaced matched only the first two shapes — so it read a smaller set than
    the code raises and every "missing row" check below would have been quietly narrower
    than it claimed.
    """
    import ast
    import importlib

    codes: set[str] = set()
    for name in _RAISING_MODULES:
        mod = importlib.import_module(name)
        tree = ast.parse(pathlib.Path(mod.__file__).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            named = (isinstance(func, ast.Name) and func.id == "RoomError") or (
                isinstance(func, ast.Attribute) and func.attr == "RoomError"
            )
            if not named:
                continue
            first = node.args[0]
            assert isinstance(first, ast.Constant) and isinstance(first.value, str), (
                f"{name}: a RoomError is raised with a computed code "
                f"({type(first).__name__} at line {node.lineno}) — the wire code would then "
                f"be unknowable to every rail below. Raise a literal."
            )
            codes.add(first.value)
    assert len(codes) >= 12, f"the AST census read only {sorted(codes)} — it lost its root"
    return codes


def test_every_room_error_code_has_a_registry_row():
    """The append-only wire registry is the contract; a missing row is a bare code on the
    wire with no documented sentence."""
    from personalclaw.http_errors import HTTP_ERROR_CODES

    missing = sorted(c for c in _raised_room_error_codes() if c not in HTTP_ERROR_CODES)
    assert missing == [], f"room error codes with no registry row: {missing}"


def test_the_refusal_table_is_exhaustive_over_every_raised_room_error():
    """``_REFUSALS`` answering every raise is what makes its fallback unreachable.

    The handler no longer forwards ``exc.code``, so a raise with no row here would answer
    ``bad_request`` and drop the code the caller was meant to branch on. That degradation
    is deliberate (better than a 500) but it must never actually ship, and this is the rail
    that says so — not the fallback's own docstring.
    """
    unmapped = sorted(c for c in _raised_room_error_codes() if c not in h._REFUSALS)
    assert unmapped == [], (
        f"these RoomError codes have no _REFUSALS row in handlers/rooms.py, so they would "
        f"reach the caller as bad_request: {unmapped}"
    )
    unraised = sorted(c for c in h._REFUSALS if c not in _raised_room_error_codes())
    assert unraised == [], (
        f"these _REFUSALS rows answer a code nothing raises any more — delete them rather "
        f"than leaving a wire code no route can produce: {unraised}"
    )


def test_every_refusal_row_emits_the_code_it_is_keyed_on():
    """The price of naming each code as a literal is that it appears twice per row.

    A row keyed ``room_archived`` that emits ``room_not_found`` would be invisible to the
    append-only rail (both codes are registered literals) and to the exhaustiveness rail
    above (the key is right), and would simply put the wrong code on the wire. This is the
    check that makes the duplication safe rather than merely explicit.
    """
    import ast

    tree = ast.parse(pathlib.Path(h.__file__).read_text(encoding="utf-8"))
    table = next(
        (
            node.value
            for node in tree.body
            if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "_REFUSALS"
        ),
        None,
    )
    assert isinstance(table, ast.Dict), "_REFUSALS is no longer a module-level dict literal"
    assert len(table.keys) == len(h._REFUSALS), "the parsed table and the live one disagree"
    for key, value in zip(table.keys, table.values):
        assert isinstance(key, ast.Constant) and isinstance(key.value, str), ast.dump(key)
        emitted = [
            call.args[0].value
            for call in ast.walk(value)
            if isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id == "json_error"
            and call.args
            and isinstance(call.args[0], ast.Constant)
        ]
        assert emitted == [key.value], (
            f"the _REFUSALS row keyed {key.value!r} emits {emitted} — a row must emit its "
            f"own code, as a literal, exactly once"
        )


def test_the_room_surface_emits_no_computed_wire_code():
    """The rail this module's shape exists for, asserted where it can be read.

    ``tests/test_http_error_codes_append_only.py`` holds a tree-wide list of the
    ``json_error`` sites whose code is computed, because an expression in the code slot is
    the one way an unregistered wire code enters unseen. Eight such sites arrived with this
    surface — every route's ``except RoomError`` — and admitting them to that list would have
    been the re-baselined-ratchet move: the rail goes green and the check it was protecting
    stops policing the sites it was widened for. Pinned per-module here so a future route
    reverting to ``json_error(exc.code, ...)`` reds beside the code instead of only in a
    tree-wide list somebody else has to attribute.
    """
    from wire_error_envelopes import Census, scan_source

    census = Census()
    rel = "src/personalclaw/dashboard/handlers/rooms.py"
    scan_source(pathlib.Path(h.__file__).read_text(encoding="utf-8"), rel, census)
    assert census.emitter_sites, "the census read no json_error site at all — it is broken"
    assert census.emitter_dynamic_sites == [], (
        f"these json_error sites on the room surface compute their code, so the "
        f"append-only registry check cannot see it: {census.emitter_dynamic_sites}"
    )
    resolved = {code for _f, _ln, code in census.emitter_literal_codes}
    assert set(h._REFUSALS) <= resolved, sorted(set(h._REFUSALS) - resolved)


def test_room_routes_sit_under_the_app_scoped_prefixes():
    """An installed app cannot reach a room route unless it declares the permission.

    Inherited, not coded in `handlers/rooms.py`: `/api/rooms` is under
    `APP_SCOPED_PREFIXES` and `app_request_denial` fails closed. Asserted here because an
    inherited property is exactly the kind that silently stops holding.
    """
    from personalclaw.apps.permissions import APP_SCOPED_PREFIXES

    assert any("/api/rooms".startswith(p) for p in APP_SCOPED_PREFIXES)


def _room_doors(room: str, archive: str, export: str) -> tuple[tuple[str, str, str], ...]:
    """Every room door, each with the handler the gateway runs for it, for a room with the id
    *room*, and for rooms whose ids are a sub-path's last segment (*archive*, *export*)."""
    return (
        ("GET", "/api/rooms", "api_rooms_list"),
        ("POST", "/api/rooms", "api_rooms_create"),
        ("POST", f"/api/rooms/{room}/archive", "api_room_archive"),
        ("POST", f"/api/rooms/{room}/members", "api_room_member_add"),
        ("DELETE", f"/api/rooms/{room}/members/analyst", "api_room_member_remove"),
        ("POST", f"/api/rooms/{room}/messages", "api_room_message_post"),
        ("POST", f"/api/rooms/{room}/continue", "api_room_continue"),
        ("GET", f"/api/rooms/{room}/export", "api_room_export"),
        ("GET", f"/api/rooms/{room}", "api_room_get"),
        ("PATCH", f"/api/rooms/{room}", "api_room_update"),
        ("GET", f"/api/rooms/{archive}", "api_room_get"),
        ("PATCH", f"/api/rooms/{export}", "api_room_update"),
        ("POST", f"/api/rooms/{archive}/archive", "api_room_archive"),
        ("GET", f"/api/rooms/{export}/export", "api_room_export"),
    )


def test_each_room_door_reaches_its_own_handler(subtests):
    """The gateway's route table runs each room door's own handler: every sub-path, the room
    itself (read and renamed), and the doors of a room whose id is a sub-path's name. A room's
    id is its title's slug, so a room called "Archive" has the id `archive`.
    `/api/rooms/{room_id}` taking a sub-path's request, or a sub-path taking the room's, is the
    failure `/api/channels/trust` shipped once."""
    from gateway_routes_shared import handler_for
    from table_rows import row

    ids = [store.create_room(title).id for title in ("Design review", "Archive", "Export")]
    assert ids == ["design-review", "archive", "export"]
    doors = _room_doors(*ids)
    assert len(doors) == 14, "a door was dropped from the table"
    for method, path, name in doors:
        with row(subtests, door=f"{method} {path}"):
            assert handler_for(method, path) is getattr(h, name), (method, path)


# ── the turn the message route now starts ──────────────────────────────────


class _RecordingRoomTurn:
    """Captures the room the route hands to ``rooms.arbiter``, and the queue it found there.

    The round itself is exercised against real providers in `test_rooms_arbiter.py`; what only
    the HTTP layer can get wrong is WHETHER it hands the round over, with the queue already on
    disk, and whether the task outlives the request — which is what this records.
    """

    def __init__(self) -> None:
        self.rounds: list[tuple[str, list[str]]] = []

    async def __call__(self, state, sessions, room_id):
        self.rounds.append((room_id, store.require_room(room_id).pending_queue))
        return []


class _FakeState:
    """The two attributes the route touches on the dashboard state, and nothing else."""

    def __init__(self) -> None:
        self.sessions = object()
        self._background_tasks: set = set()


def _post_message_with_state(room_id, payload, state):
    req = _json_request("POST", f"/api/rooms/{room_id}/messages", payload, room_id=room_id)
    req.app["state"] = state

    async def drive():
        response = await h.api_room_message_post(req)
        # Let the background round run before the loop closes; a task the route forgot to
        # keep a reference to would be collectable here instead.
        await asyncio.gather(*list(state._background_tasks))
        return response

    return asyncio.run(drive())


def test_posting_a_message_starts_the_round_for_the_listening_members(cfg, monkeypatch):
    """The residual, at the route: the human's line is what puts members on a session."""
    recorder = _RecordingRoomTurn()
    monkeypatch.setattr(h.arbiter, "drain_round", recorder)

    room_id = _body(_create("Round"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})
    _add_member(room_id, {"name": "skeptic", "listen_policy": "mention"})
    state = _FakeState()

    response = _post_message_with_state(room_id, {"content": "what should we charge?"}, state)

    assert response.status == 201
    room = _body(response)["room"]
    assert room["owed"] == ["analyst"], "the mention-only member was not named"
    assert room["round_running"] is True, "and the round answering it is already running"
    assert recorder.rounds == [(room_id, ["analyst"])], "the queue was on disk before it started"
    assert state._background_tasks == set(), "the finished task is discarded, not retained"


def test_a_room_with_no_listening_member_starts_no_round(cfg, monkeypatch):
    """A room of observers costs nothing: no provider is opened and no task is created."""
    recorder = _RecordingRoomTurn()
    monkeypatch.setattr(h.arbiter, "drain_round", recorder)

    room_id = _body(_create("Observers"))["room"]["id"]
    _add_member(room_id, {"name": "analyst", "listen_policy": "silent"})
    state = _FakeState()

    response = _post_message_with_state(room_id, {"content": "anyone?"}, state)

    room = _body(response)["room"]
    assert (room["owed"], room["round_running"]) == ([], False)
    assert recorder.rounds == [], "nobody was listening, so nothing was started"


def test_the_humans_message_is_durable_even_when_no_session_manager_exists(
    cfg, monkeypatch, caplog
):
    """The human's words are the part they cannot re-derive, so the 201 does not depend on
    the round being startable — but the dropped round is logged at ERROR, never swallowed, and
    the room says so too: it owes analyst a turn and nothing is running it, which is what
    "interrupted" means on the wire."""
    import logging

    monkeypatch.setattr(h.arbiter, "drain_round", _RecordingRoomTurn())
    room_id = _body(_create("No manager"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})

    with caplog.at_level(logging.ERROR, logger="personalclaw.dashboard.handlers.rooms"):
        response = _post_message(room_id, {"content": "still recorded"})

    assert response.status == 201
    assert store.read_messages(room_id)[0]["content"] == "still recorded"
    assert "takes no turn" in caplog.text
    room = _body(response)["room"]
    assert (room["owed"], room["round_running"]) == (["analyst"], False)


# ── a round the user can follow, and one a restart cannot lose ──────────────
#
# Driven through the routes with the SHIPPED round behind them — real `rooms.arbiter`, real
# `rooms.turn`, provider doubles that stream `LLMEvent` frames — because every defect here was a
# gap between what the room did and what the room SAID it did, and only the wire can show that.


class _LiveState:
    """A dashboard state with a real session manager behind it: the round actually runs."""

    def __init__(self, sessions) -> None:
        self.sessions = sessions
        self._background_tasks: set = set()


def _live_request(method, path, payload, state, **match_info):
    req = _json_request(method, path, payload, **match_info)
    req.app["state"] = state
    return req


async def _post_live(room_id, content, state):
    return await h.api_room_message_post(
        _live_request(
            "POST", f"/api/rooms/{room_id}/messages", {"content": content}, state, room_id=room_id
        )
    )


async def _get_live(room_id, state):
    return _body(
        await h.api_room_get(
            _live_request("GET", f"/api/rooms/{room_id}", None, state, room_id=room_id)
        )
    )


async def _settle(state):
    """Let every round this state started run to its end."""
    await asyncio.gather(*list(state._background_tasks))


def _notes(room_id):
    """The lines the ROOM wrote, as ``(about, text)``."""
    return [
        (m.get("speaker", ""), m["content"])
        for m in store.read_messages(room_id)
        if m.get("role") == store.ROOM_NOTE_ROLE
    ]


class _HangingProvider:
    """A member whose turn never ends by itself — the turn a restart cuts off."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()

    async def stream(self, message: str):
        from personalclaw.llm.events import EVENT_TEXT_CHUNK, AgentEvent

        self.entered.set()
        await asyncio.Event().wait()  # never set: only a cancellation ends this turn
        yield AgentEvent(kind=EVENT_TEXT_CHUNK, text="unreachable")


class _HangingSessions:
    """Every member's provider hangs, like a local model that has not answered yet."""

    def __init__(self) -> None:
        self.providers: dict[str, _HangingProvider] = {}

    async def get_or_create(self, key, agent=None, **kwargs):
        return self.providers.setdefault(key, _HangingProvider()), True, False

    def release(self, key, *, cleanup=False):
        pass


def test_a_failed_turn_is_said_in_the_room_and_spends_no_exchange(cfg):
    """A member whose turn fails used to VANISH: the log said "the round continues", the room
    showed nothing, and the counter read as if it had spoken.

    Both halves at once, because they are one defect seen from two sides — the budget counts
    exchanges, and a turn that produced nothing is not one.
    """
    from tests.test_rooms_store import _StreamingSessions

    room_id = _body(_create("Failing"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})
    _add_member(room_id, {"name": "skeptic"})
    state = _LiveState(
        _StreamingSessions(
            replies={f"room:{room_id}:skeptic": "still here"},
            dying=[f"room:{room_id}:analyst"],
        )
    )

    async def drive():
        await _post_live(room_id, "go", state)
        await _settle(state)
        return await _get_live(room_id, state)

    payload = asyncio.run(drive())

    notes = _notes(room_id)
    assert len(notes) == 1, notes
    about, text = notes[0]
    assert about == "analyst", "the note is ABOUT the member that failed"
    assert text.startswith("analyst could not take its turn."), text
    assert "the provider died mid-turn" in text, "and it says why"
    assert payload["room"]["rounds_used"] == 1, "only skeptic's reply was an exchange"


def test_an_addressed_members_failure_is_said_before_anyone_answers_for_it(cfg):
    """`@skeptic …` with skeptic's turn failing: the others used to answer in its place, with
    nothing on screen saying skeptic never spoke.

    The note lands in skeptic's slot — BEFORE the member who speaks next — so the human reads the
    failure where the answer should have been, and the next member is fed it rather than a gap.
    """
    from tests.test_rooms_store import _StreamingSessions

    room_id = _body(_create("Addressed"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})
    _add_member(room_id, {"name": "skeptic"})
    sessions = _StreamingSessions(
        replies={f"room:{room_id}:analyst": "the risk is the venue"},
        dying=[f"room:{room_id}:skeptic"],
    )
    state = _LiveState(sessions)

    async def drive():
        await _post_live(room_id, "@skeptic what is the single biggest risk?", state)
        await _settle(state)

    asyncio.run(drive())

    lines = [(m["role"], m.get("speaker", "")) for m in store.read_messages(room_id)]
    assert lines == [
        ("user", ""),
        (store.ROOM_NOTE_ROLE, "skeptic"),
        ("assistant", "analyst"),
    ], lines
    fed = sessions.providers[f"room:{room_id}:analyst"].prompts[0]
    assert "[room]: skeptic could not take its turn." in fed, "analyst knows skeptic did not answer"


def test_a_member_that_writes_nothing_is_said_in_the_room_and_spends_no_exchange(cfg):
    """The same vanishing turn by another road: a model that returns no text.

    An empty ASSISTANT line would put a position in the member's mouth, so none is written — but a
    ROOM note saying the turn came back empty is the room's own words, and without it the member
    was queued, "answered", and left no trace.
    """
    from tests.test_rooms_store import _StreamingSessions

    room_id = _body(_create("Blank"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})
    state = _LiveState(_StreamingSessions(replies={f"room:{room_id}:analyst": "   "}))

    async def drive():
        await _post_live(room_id, "go", state)
        await _settle(state)
        return await _get_live(room_id, state)

    payload = asyncio.run(drive())

    assert _notes(room_id) == [("analyst", "analyst took its turn but wrote nothing.")]
    assert [m["role"] for m in store.read_messages(room_id)] == ["user", store.ROOM_NOTE_ROLE]
    assert payload["room"]["rounds_used"] == 0


def test_the_room_says_a_round_is_running_while_it_is_and_who_is_answering(cfg):
    """What the surface follows a round BY. The view used to guess — subtracting everyone who had
    EVER spoken from the queue — so once every member had spoken once it concluded that nobody was
    owed anything and stopped updating. The backend is the one that knows, so it says.
    """
    room_id = _body(_create("Live"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})
    _add_member(room_id, {"name": "skeptic"})
    sessions = _HangingSessions()
    state = _LiveState(sessions)

    async def drive():
        posted = _body(await _post_live(room_id, "go", state))
        provider = await _wait_for_turn(sessions, f"room:{room_id}:analyst")
        during = await _get_live(room_id, state)
        for task in list(state._background_tasks):
            task.cancel()
        await asyncio.gather(*list(state._background_tasks), return_exceptions=True)
        return posted, provider, during

    posted, _provider, during = asyncio.run(drive())

    room = during["room"]
    assert room.get("round_running") is True
    assert room.get("speaking") == "analyst", "the member whose turn is open, by name"
    assert room["pending_queue"] == ["skeptic"], "and who is still owed one, in order"
    assert posted["room"]["pending_queue"] == ["analyst", "skeptic"], "the queue it just built"


async def _wait_for_turn(sessions, key):
    for _ in range(200):
        provider = sessions.providers.get(key)
        if provider is not None and provider.entered.is_set():
            return provider
        await asyncio.sleep(0)
    raise AssertionError(f"{key}'s turn never started")


def test_a_round_cut_off_by_a_restart_is_interrupted_not_lost_and_continue_finishes_it(cfg):
    """🔴 The restart defect, end to end. A gateway that stops mid-round kills the round's task;
    the human's message then sat unanswered with no queue and no notice, because the queue lived
    in that task's memory.

    Now the queue and the open turn are on disk, so a NEW gateway (a fresh state with no task in
    it) reads the room as interrupted — owing the cut-off member first — and Continue runs it to
    the end without the human re-sending anything.
    """
    from tests.test_rooms_store import _StreamingSessions

    room_id = _body(_create("Restarted"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})
    _add_member(room_id, {"name": "skeptic"})
    before = _HangingSessions()
    dying_gateway = _LiveState(before)

    async def crash_mid_turn():
        await _post_live(room_id, "what should we charge?", dying_gateway)
        await _wait_for_turn(before, f"room:{room_id}:analyst")
        for task in list(dying_gateway._background_tasks):
            task.cancel()  # what shutdown does to an in-flight round
        await asyncio.gather(*list(dying_gateway._background_tasks), return_exceptions=True)

    asyncio.run(crash_mid_turn())

    after = _StreamingSessions(
        replies={
            f"room:{room_id}:analyst": "charge more",
            f"room:{room_id}:skeptic": "charge less",
        }
    )
    new_gateway = _LiveState(after)

    room = asyncio.run(_get_live(room_id, new_gateway))["room"]
    assert (room.get("speaking"), room["pending_queue"]) == (
        "analyst",
        ["skeptic"],
    ), "the cut-off turn and the one behind it survived the restart"
    assert room["round_running"] is False, "and nothing is running them — that is 'interrupted'"
    assert room["rounds_used"] == 0, "the cut-off turn spoke no words, so it spent no exchange"

    async def continue_it():
        continued = await h.api_room_continue(
            _live_request(
                "POST", f"/api/rooms/{room_id}/continue", None, new_gateway, room_id=room_id
            )
        )
        await _settle(new_gateway)
        return continued, await _get_live(room_id, new_gateway)

    continued, done = asyncio.run(continue_it())

    assert continued.status == 200
    spoken = [
        (m.get("speaker", ""), m["content"])
        for m in store.read_messages(room_id)
        if m["role"] == "assistant"
    ]
    assert spoken == [("analyst", "charge more"), ("skeptic", "charge less")]
    assert [m["role"] for m in store.read_messages(room_id)].count(
        "user"
    ) == 1, "nothing was re-sent: Continue answers the message already on the transcript"
    final = done["room"]
    assert (final["speaking"], final["pending_queue"], final["round_running"]) == ("", [], False)
    assert final["rounds_used"] == 2


def test_continue_starts_nothing_on_a_room_that_is_not_interrupted(cfg):
    """Continue finishes an INTERRUPTED round and nothing else.

    A room that owes nothing, and a room PAUSED at its budget, are both answered as they stand:
    a double click wants a room that is not interrupted, which is already true, and a budget
    pause's only resume is a human message — continuing it without one is the very thing the
    budget exists to stop. An archived room refuses outright: nobody may speak in it.
    """
    room_id = _body(_create("Not interrupted"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})
    state = _LiveState(object())

    def _continue():
        async def go():
            return await h.api_room_continue(
                _live_request(
                    "POST", f"/api/rooms/{room_id}/continue", None, state, room_id=room_id
                )
            )

        return asyncio.run(go())

    idle = _continue()
    assert idle.status == 200 and _body(idle)["room"]["round_running"] is False
    assert state._background_tasks == set(), "an idle room owes nothing, so nothing started"

    store.set_pending_queue(room_id, ["analyst"])
    store.pause_room(room_id)
    paused = _continue()
    assert paused.status == 200
    assert (_body(paused)["room"]["paused"], _body(paused)["room"]["owed"]) == (True, ["analyst"])
    assert state._background_tasks == set(), "a budget pause resumes on a human message only"

    store.archive_room(room_id)
    archived = _continue()
    assert archived.status == 409
    assert _body(archived)["error"]["code"] == "room_archived"


# ── The per-room budget write path, and the member facts its UI renders ──────────


def _patch_room(room_id, payload):
    return asyncio.run(
        h.api_room_update(_json_request("PATCH", f"/api/rooms/{room_id}", payload, room_id=room_id))
    )


def test_the_per_room_budget_is_settable_and_not_merely_readable(cfg):
    """`Room.round_budget` was published on the wire with NO writer anywhere.

    That is worse than an absent field: a client could read a per-room budget it had no way to
    set, which reads as "this is configurable" while being false. It needed either a write path
    or to come off the wire; this is the write path.
    """
    room_id = _body(_create("Budget room"))["room"]["id"]
    assert _body(_get(room_id))["room"]["round_budget"] == 0, "inherits by default"

    response = _patch_room(room_id, {"round_budget": 12})

    assert response.status == 200
    payload = _body(response)["room"]
    assert payload["round_budget"] == 12
    assert payload["effective_round_budget"] == 12, "the override wins over the configured default"
    # And it is PERSISTED — a value that only lived in the response would be a write that did not
    # happen.
    assert store.require_room(room_id).round_budget == 12


def test_zero_puts_a_room_back_on_the_configured_default(cfg):
    """0 is a real value and the way BACK, so it must be accepted rather than treated as unset."""
    room_id = _body(_create("Budget room"))["room"]["id"]
    _patch_room(room_id, {"round_budget": 12})

    payload = _body(_patch_room(room_id, {"round_budget": 0}))["room"]

    assert payload["round_budget"] == 0
    assert payload["effective_round_budget"] == cfg.rooms.round_budget


def test_an_out_of_range_budget_is_refused_rather_than_clamped(cfg):
    """Refused, because clamping would store a ceiling its author did not choose.

    The accepted range is the SAME one `rooms.round_budget` takes in `_EDITABLE_CONFIG` (1-100),
    plus 0 for inherit: a per-room override that accepted a value the config key refuses would
    make the two controls disagree about what a legal budget is.
    """
    room_id = _body(_create("Budget room"))["room"]["id"]

    for bad in (-1, 101, "six", 1.5, True):
        response = _patch_room(room_id, {"round_budget": bad})
        assert response.status == 400, bad
        assert _body(response)["error"]["code"] == "room_round_budget_invalid", bad
    assert store.require_room(room_id).round_budget == 0, "a refusal writes nothing"


def test_the_budget_route_owns_one_key_and_says_so(cfg):
    """A PATCH that ignored an unknown key would let a caller believe it changed something."""
    room_id = _body(_create("Budget room"))["room"]["id"]

    for payload in ({"title": "renamed"}, {"round_budget": 3, "paused": True}, {}):
        response = _patch_room(room_id, payload)
        assert response.status == 400, payload
        assert _body(response)["error"]["code"] in (
            "room_round_budget_invalid",
            "bad_request",
        ), payload
    assert store.require_room(room_id).title == "Budget room"


def test_an_archived_room_refuses_a_budget_change(cfg):
    room_id = _body(_create("Budget room"))["room"]["id"]
    asyncio.run(
        h.api_room_archive(
            _json_request("POST", f"/api/rooms/{room_id}/archive", None, room_id=room_id)
        )
    )

    response = _patch_room(room_id, {"round_budget": 9})

    assert response.status == 409
    assert _body(response)["error"]["code"] == "room_archived"


def test_the_wire_publishes_the_budget_ceiling_the_writer_accepts(cfg):
    """So a UI stepper takes its bounds from the save path instead of restating them.

    A control whose range disagrees with the writer's is an offer the writer refuses.
    """
    room_id = _body(_create("Budget room"))["room"]["id"]
    assert _body(_get(room_id))["room"]["max_round_budget"] == store.MAX_ROOM_ROUND_BUDGET
    # The claim is that the number is USABLE as a bound, so the boundary itself is exercised.
    assert _patch_room(room_id, {"round_budget": store.MAX_ROOM_ROUND_BUDGET}).status == 200
    assert _patch_room(room_id, {"round_budget": store.MAX_ROOM_ROUND_BUDGET + 1}).status == 400


def test_the_wire_publishes_the_member_ceiling_the_writer_enforces(cfg):
    """So the member picker can refuse the ninth agent instead of offering it.

    At 8/8 the panel still offered an agent and "Add to the room" answered 400
    `room_member_limit` — an offer the writer refuses, with a Retry that could never succeed.
    The ceiling is `rooms.max_members`, which the operator can change, so the UI must read the
    number the writer enforces rather than restate the default.
    """
    from personalclaw.config.loader import AgentProfile

    cfg.rooms.max_members = 2
    cfg.agents["writer"] = AgentProfile()
    room_id = _body(_create("Ceiling room"))["room"]["id"]
    assert _body(_get(room_id))["room"]["max_members"] == 2
    assert _body(_list())["rooms"][0]["max_members"] == 2, "the list carries it too"
    # The claim is that the number is the one ENFORCED, so the boundary itself is exercised.
    assert _add_member(room_id, {"name": "analyst"}).status == 201
    assert _add_member(room_id, {"name": "skeptic"}).status == 201
    refused = _add_member(room_id, {"name": "writer"})
    assert refused.status == 400
    assert _body(refused)["error"]["code"] == "room_member_limit"


def test_member_bindings_report_the_model_and_runtime_each_member_actually_holds(cfg):
    """The member chips need the binding, and it is not derivable from the room record."""
    from personalclaw.config.loader import AgentProfile

    cfg.agents["analyst"] = AgentProfile(
        model="gemma4:12b", provider="native", description="numbers"
    )
    cfg.agents["skeptic"] = AgentProfile(model="", provider="acp:claude-code")
    room_id = _body(_create("Bindings"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})
    _add_member(room_id, {"name": "skeptic"})

    rows = {r["name"]: r for r in _body(_get(room_id))["member_bindings"]}

    assert rows["analyst"] == {
        "name": "analyst",
        "configured": True,
        "model": "gemma4:12b",
        "provider": "native",
        "description": "numbers",
        # Set only for a pin that cannot run (`provider_bridge.agent_model_problem`).
        "model_unavailable": None,
    }
    # An empty model is a REAL state (the binding runs on the configured default for its use
    # case), so it is passed through rather than substituted.
    assert rows["skeptic"]["model"] == ""
    assert rows["skeptic"]["provider"] == "acp:claude-code"


def test_a_member_whose_binding_was_deleted_reports_unknown_not_the_default_agents_model(cfg):
    """🔴 THE FABRICATED-VALUE RAIL, and the reason this join does not use the ordinary path.

    `config.loader.resolve_agent_bindings` falls back to ``default_agent`` for an unknown name —
    its own docstring says so — so asking it would report the DEFAULT agent's model as this
    member's. A member whose binding vanished would then render as healthy, bound to a model it is
    not. ``configured: false`` with EMPTY fields is the honest answer.
    """
    from personalclaw.config.loader import AgentProfile

    cfg.agents["analyst"] = AgentProfile(model="gemma4:12b")
    cfg.default_agent = "analyst"
    room_id = _body(_create("Ghost"))["room"]["id"]
    _add_member(room_id, {"name": "skeptic"})
    # The binding is removed AFTER the member was added — `add_member` fails closed on an unknown
    # name, so this is the only way to reach the state, and it is reachable.
    del cfg.agents["skeptic"]

    row = _body(_get(room_id))["member_bindings"][0]

    assert row == {"name": "skeptic", "configured": False, "model": "", "provider": ""}
    assert "gemma4:12b" not in json.dumps(row), "the default agent's model must not leak in"


def test_the_room_payload_carries_everything_one_poll_needs(cfg):
    """The surface reads the room, its posture, its bindings and its transcript as ONE picture.

    Splitting them across routes would triple the polling traffic for state that is only ever read
    together — so the shape is asserted rather than left to a caller to discover.
    """
    room_id = _body(_create("One poll"))["room"]["id"]
    _add_member(room_id, {"name": "analyst", "role_blurb": "argues from the numbers"})

    payload = _body(_get(room_id))

    assert set(payload) == {"room", "member_posture", "member_bindings", "messages"}
    assert [r["name"] for r in payload["member_posture"]] == ["analyst"]
    assert [r["name"] for r in payload["member_bindings"]] == ["analyst"]
    room = payload["room"]
    # The three the pause card renders, plus the queue it lists.
    for field in ("paused", "rounds_used", "effective_round_budget", "pending_queue"):
        assert field in room, field
    # And the three the view follows a round by: who is answering, who is owed, and whether a
    # round is running at all — answers the view cannot compute, so the payload carries them.
    for field in ("speaking", "owed", "round_running"):
        assert field in room, field


# ── Continue asks before a cut-off turn's changes can run again ─────────────────────────────

#: A member's call, as its runtime makes it: (id, tool, declared risk, input, finished).
WRITE = ("c1", "write_file", "caution", {"path": "notes/price.md", "content": "charge more"}, True)
READ = ("c1", "read_file", "safe", {"path": "notes/price.md"}, True)
WRITING = (
    "c1",
    "write_file",
    "caution",
    {"path": "notes/price.md", "content": "charge more"},
    False,
)


class _WorksThenHangsProvider:
    """A member that makes its calls, sees each one it finishes come back, and then hangs: the
    turn a restart cuts off after its calls ran."""

    def __init__(self, calls) -> None:
        self.calls = calls
        self.entered = asyncio.Event()

    async def stream(self, message: str):
        from personalclaw.llm.events import EVENT_TEXT_CHUNK, AgentEvent

        async for event in self._calls_only():
            yield event
        self.entered.set()
        await asyncio.Event().wait()  # only a cancellation ends this turn
        yield AgentEvent(kind=EVENT_TEXT_CHUNK, text="unreachable")

    async def _calls_only(self):
        """Its calls, and nothing after them."""
        from personalclaw.llm.events import EVENT_TOOL_CALL, EVENT_TOOL_RESULT, AgentEvent

        for call_id, title, risk, args, finished in self.calls:
            yield AgentEvent(
                kind=EVENT_TOOL_CALL,
                tool_call_id=call_id,
                title=title,
                risk_level=risk,
                tool_input=args,
            )
            if finished:
                yield AgentEvent(
                    kind=EVENT_TOOL_RESULT,
                    tool_call_id=call_id,
                    title=title,
                    tool_output="ok",
                    tool_meta={"ok": True},
                )


class _WorksThenHangsSessions(_HangingSessions):
    def __init__(self, calls) -> None:
        super().__init__()
        self._calls = calls

    async def get_or_create(self, key, agent=None, **kwargs):
        return self.providers.setdefault(key, _WorksThenHangsProvider(self._calls)), True, False


def _cut_off_after(room_id, calls):
    """The analyst's turn makes *calls* and then the gateway stops; the room is interrupted."""
    before = _WorksThenHangsSessions(calls)
    dying = _LiveState(before)

    async def crash():
        await _post_live(room_id, "what should we charge?", dying)
        await _wait_for_turn(before, f"room:{room_id}:analyst")
        for task in list(dying._background_tasks):
            task.cancel()
        await asyncio.gather(*list(dying._background_tasks), return_exceptions=True)

    asyncio.run(crash())


def _room_with_a_cut_off_turn(calls):
    from tests.test_rooms_store import _StreamingSessions

    room_id = _body(_create("Cut off"))["room"]["id"]
    _add_member(room_id, {"name": "analyst"})
    _add_member(room_id, {"name": "skeptic"})
    _cut_off_after(room_id, calls)
    after = _StreamingSessions(
        replies={
            f"room:{room_id}:analyst": "charge more",
            f"room:{room_id}:skeptic": "charge less",
        }
    )
    return room_id, after, _LiveState(after)


def _continue(room_id, state, payload=None, *, app=""):
    async def go():
        req = _live_request(
            "POST", f"/api/rooms/{room_id}/continue", payload, state, room_id=room_id
        )
        if app:
            req["app"] = app
        answered = await h.api_room_continue(req)
        await asyncio.gather(*list(state._background_tasks))
        return answered

    return asyncio.run(go())


def _spoken(room_id):
    return [
        (m.get("speaker", ""), m["content"])
        for m in store.read_messages(room_id)
        if m["role"] == "assistant"
    ]


def test_continue_asks_before_a_cut_off_turns_finished_write_runs_again(cfg):
    """🔴 Red before: Continue answered 200 and ran the cut-off turn again from its start, on a
    runner that remembers nothing of its first attempt, so the file it wrote could be written
    again. Now it asks, naming the write, runs nothing until she says yes, and then finishes."""
    room_id, after, state = _room_with_a_cut_off_turn([WRITE])
    assert [c["state"] for c in store.require_room(room_id).speaking_calls] == ["completed"]

    asked = _continue(room_id, state)

    assert asked.status == 409, _body(asked)
    error = _body(asked)["error"]
    assert error["code"] == "retry_repeats_steps"
    assert error["detail"]["steps"] == [{"tool": "write_file", "target": "notes/price.md"}]
    assert store.require_room(room_id).speaking == "analyst", "the cut-off turn is still owed"
    assert after.providers == {}, "nothing ran before she answered"

    done = _continue(room_id, state, {"confirm": error["detail"]["confirm"]})

    assert done.status == 200
    assert _spoken(room_id) == [("analyst", "charge more"), ("skeptic", "charge less")]
    room = store.require_room(room_id)
    assert (room.speaking, room.speaking_calls) == ("", []), "a finished turn keeps no calls"


def test_continue_asks_about_a_write_the_turn_was_cut_off_in(cfg):
    room_id, after, state = _room_with_a_cut_off_turn([WRITING])
    asked = _continue(room_id, state)
    assert asked.status == 409
    steps = _body(asked)["error"]["detail"]["steps"]
    assert steps == [{"tool": "write_file", "target": "notes/price.md", "running": True}]
    assert after.providers == {}


def test_continue_runs_a_cut_off_turn_that_only_read_unasked(cfg):
    """The control: a turn whose finished calls only read repeats nothing, so asking on every
    Continue cannot pass."""
    room_id, after, state = _room_with_a_cut_off_turn([READ])
    assert store.require_room(room_id).speaking_calls[0]["effect"] == "read"
    done = _continue(room_id, state)
    assert done.status == 200
    assert _spoken(room_id) == [("analyst", "charge more"), ("skeptic", "charge less")]


def test_continue_asks_again_for_a_yes_to_other_steps(cfg):
    room_id, after, state = _room_with_a_cut_off_turn([WRITE])
    stale = _continue(room_id, state, {"confirm": "0" * 32})
    assert stale.status == 409 and _body(stale)["error"]["detail"]["confirm"] != "0" * 32
    assert after.providers == {}


@pytest.mark.parametrize(
    "later",
    [
        pytest.param({"id": "c2"}, id="another-call"),
        pytest.param(
            {"input": '{"path": "notes/cost.md", "content": "charge more"}'},
            id="same-id-another-file",
        ),
    ],
)
def test_a_yes_to_a_cut_off_turns_steps_is_asked_again_once_it_made_another(cfg, later):
    """Her yes is to the steps she was shown. A step the turn records after she was asked (another
    call, or another file under the same id from a runtime that reuses ids) is one she did not
    see, so that yes is asked again and nothing runs."""
    room_id, after, state = _room_with_a_cut_off_turn([WRITE])
    shown = _body(_continue(room_id, state))["error"]["detail"]["confirm"]
    first = store.require_room(room_id).speaking_calls[0]
    store.record_call(room_id, "analyst", {**first, **later})

    stale = _continue(room_id, state, {"confirm": shown})

    assert stale.status == 409, _body(stale)
    assert _body(stale)["error"]["detail"]["confirm"] not in ("", shown)
    assert after.providers == {}, "nothing ran on a yes to other steps"
    assert store.require_room(room_id).speaking == "analyst"


def test_an_app_cannot_continue_a_turn_that_wrote_for_her(cfg):
    room_id, after, state = _room_with_a_cut_off_turn([WRITE])
    confirm = _body(_continue(room_id, state))["error"]["detail"]["confirm"]
    refused = _continue(room_id, state, {"confirm": confirm}, app="some-app")
    assert refused.status == 409
    error = _body(refused)["error"]
    assert error["code"] == "retry_repeats_steps" and "detail" not in error
    assert "from the dashboard" in error["message"]
    assert after.providers == {}


def test_a_message_to_a_room_whose_cut_off_turn_wrote_asks_first_and_writes_nothing(cfg):
    """A message reopens the cut-off turn too, so it asks the same question before its line is
    written, and is taken once she says yes."""
    room_id, after, state = _room_with_a_cut_off_turn([WRITE])
    before = len(store.read_messages(room_id))

    async def say(payload):
        posted = await h.api_room_message_post(
            _live_request("POST", f"/api/rooms/{room_id}/messages", payload, state, room_id=room_id)
        )
        await asyncio.gather(*list(state._background_tasks))
        return posted

    asked = asyncio.run(say({"content": "and the floor?"}))
    assert asked.status == 409 and _body(asked)["error"]["code"] == "retry_repeats_steps"
    assert len(store.read_messages(room_id)) == before, "the message was written before her yes"
    assert after.providers == {}

    confirm = _body(asked)["error"]["detail"]["confirm"]
    posted = asyncio.run(say({"content": "and the floor?", "confirm": confirm}))
    assert posted.status == 201
    assert [s for s, _ in _spoken(room_id)][:1] == ["analyst"]


def test_stream_and_collect_tells_of_each_call_when_made_and_when_finished():
    """The seam the room records calls through: each call twice, made and finished, asked or not;
    a fault in the callback never breaks the turn; and a caller that passes none sees nothing."""
    from personalclaw.llm.events import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AgentEvent
    from personalclaw.llm_helpers import stream_and_collect

    class _Provider:
        async def stream(self, message):
            async for event in _WorksThenHangsProvider([WRITE])._calls_only():
                yield event
            yield AgentEvent(kind=EVENT_TEXT_CHUNK, text="done")
            yield AgentEvent(kind=EVENT_COMPLETE)

    seen: list[tuple[str, str | None]] = []

    def told(card, result):
        seen.append((card.title, None if result is None else result.kind))
        raise RuntimeError("a record that fails")

    assert asyncio.run(stream_and_collect(_Provider(), "go", on_tool_step=told)) == "done"
    assert seen == [("write_file", None), ("write_file", "tool_result")]
    assert asyncio.run(stream_and_collect(_Provider(), "go")) == "done"
