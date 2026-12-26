"""The agent can send you a zip archive, and everyone is told that nobody looked inside it.

``notify_attachment`` sent text only: it reads a file and holds it back when it finds something
sensitive, which it does not do for an archive. So an agent that had packed a site or a set of
reports had no way to hand it over. A zip archive is now sent as it is. Every other check stays in
front of it, and nothing else that cannot be read is let through.
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import ClientResponse, web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state, signed_in

from personalclaw import mcp_core
from personalclaw.config import loader
from personalclaw.dashboard.handlers.files import api_outbox_download, api_outbox_notify

pytestmark = pytest.mark.quick


def _zip() -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("site/index.html", "<h1>Totals by city</h1>" * 40)
        archive.writestr("site/pixel.bin", bytes(range(256)))
    return packed.getvalue()


def _too_large(path: Path) -> None:
    """A zip archive past any size a sent file may have. It takes no room: its middle is a hole."""
    with path.open("wb") as file:
        file.write(b"PK\x03\x04")
        file.seek(300 * 1024 * 1024)
        file.write(_zip())


@pytest.fixture
def sending(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A home, a workspace and an outbox of the test's own, and what the gateway was told."""
    root = Path(os.path.realpath(tmp_path))
    home, work, outbox = root / "home", root / "work", root / "outbox"
    for folder in (home, work, outbox):
        folder.mkdir()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setattr(loader, "outbox_dir", lambda: outbox)
    told: list[dict] = []
    monkeypatch.setattr(
        mcp_core,
        "_post",
        lambda _route, body, *_a, **_k: told.append(body)
        or {"ok": True, "shown": True, "unchecked": True},
    )

    def send(path: Path) -> str:
        return str(mcp_core._call_tool("notify_attachment", {"path": str(path)}))

    return SimpleNamespace(home=home, work=work, outbox=outbox, told=told, send=send)


def test_a_zip_reaches_the_outbox_as_it_is(sending):
    """Closest test: ``test_an_ordinary_file_still_reaches_the_outbox``, whose file is text."""
    packed = _zip()
    source = sending.work / "site.zip"
    source.write_bytes(packed)

    answer = sending.send(source)

    assert (sending.outbox / "site.zip").read_bytes() == packed
    assert [body["filename"] for body in sending.told] == ["site.zip"]
    assert "nobody looked inside" in answer, answer


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("photo.png", b"\x89PNG\r\n\x1a\n\xff\xfe"),
        ("report.docx", _zip()),
        ("page.zip", b"<script>\xff</script>" + _zip()),
        ("cut-off.zip", _zip()[:60] + b"\xff"),
    ],
    ids=["no archive", "an archive under another name", "a page before an archive", "a broken one"],
)
def test_nothing_else_that_cannot_be_read_is_sent(sending, name, content):
    """Closest test: ``test_a_zip_reaches_the_outbox_as_it_is``, the one kind let through."""
    source = sending.work / name
    source.write_bytes(content)

    answer = sending.send(source)

    assert "only UTF-8 text files and .zip archives are supported" in answer, answer
    assert list(sending.outbox.iterdir()) == [] and sending.told == []


def test_a_zip_is_held_back_where_any_other_file_is(sending):
    """The check of where a file is comes first, whatever the file holds: here the workspace's zip
    is another name of a file PersonalClaw keeps for itself.

    Closest test: ``test_each_door_holds_a_linked_file_back``, whose files are all text."""
    kept = sending.home / "security_events.jsonl"
    kept.write_bytes(_zip())
    source = sending.work / "site.zip"
    os.link(kept, source)

    answer = sending.send(source)

    assert "nobody looked inside" not in answer, answer
    assert list(sending.outbox.iterdir()) == [] and sending.told == []


def test_a_zip_too_large_to_send_is_refused(sending):
    """The limit on a sent file's size holds for an archive as for any other file.

    Closest test: ``test_a_zip_is_held_back_where_any_other_file_is``, the other check in front."""
    source = sending.work / "site.zip"
    _too_large(source)

    answer = sending.send(source)

    assert "nobody looked inside" not in answer, answer
    assert list(sending.outbox.iterdir()) == [] and sending.told == []


def test_the_answer_says_that_nobody_looked_inside_wherever_the_file_shows():
    """Closest test: ``test_the_tools_answer_says_where_the_file_shows``, whose files were read."""
    said = mcp_core._where_it_shows({"ok": True, "shown": True, "unchecked": True})
    assert said == "; it shows in this chat; nobody looked inside it"
    said = mcp_core._where_it_shows({"ok": True, "shown": False, "unchecked": True})
    assert "in the outbox" in said and said.endswith("; nobody looked inside it")
    assert "nobody" not in mcp_core._where_it_shows({"ok": True, "shown": True, "unchecked": False})


@pytest.mark.parametrize("linked", [True, False], ids=["a channel is linked", "none is"])
def test_a_zip_is_not_offered_to_a_channel(sending, monkeypatch, linked):
    """A channel takes text only, so its no to a zip is certain, and told as a failed upload it read
    as if the file had not been sent. The agent hears that a linked channel gets none.

    Closest test: ``test_a_zip_reaches_the_outbox_as_it_is``, which sends one and asks of no
    channel."""
    asked: list[str] = []

    def post(route: str, *_a: object, **_k: object) -> dict[str, object]:
        asked.append(route)
        return {"ok": True, "shown": True, "unchecked": True, "kept_from_channel": linked}

    monkeypatch.setattr(mcp_core, "_post", post)
    source = sending.work / "site.zip"
    source.write_bytes(_zip())

    answer = sending.send(source)

    assert asked == ["/api/outbox/notify"]
    said = "File sent: site.zip; it shows in this chat; nobody looked inside it"
    assert answer == (f"{said}; a linked channel gets no zip" if linked else said)


# ── the gateway: the card in the chat, and the download ──────────────────────────────────────


@pytest.fixture
def outbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = Path(os.path.realpath(tmp_path)) / "outbox"
    folder.mkdir()
    monkeypatch.setattr(loader, "outbox_dir", lambda: folder)
    return folder


def _gateway(tmp_path: Path) -> SimpleNamespace:
    """The two outbox routes over a state with one chat, whose turn sends the file."""
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    chat = state.get_or_create_session("chat-a")
    chat.append("user", "Pack the site and send it to me.", broadcast=False)
    app = web.Application(middlewares=[signed_in])
    app["state"] = state
    app.router.add_post("/api/outbox/notify", api_outbox_notify)
    app.router.add_get("/api/outbox/{filename}", api_outbox_download)
    return SimpleNamespace(state=state, chat=chat, client=TestClient(TestServer(app)))


def _files_in(gateway: SimpleNamespace) -> list[dict]:
    return [json.loads(m["content"]) for m in gateway.chat.messages if m["role"] == "file"]


async def _told(client: TestClient, path: Path) -> ClientResponse:
    body = {"filename": path.name, "path": str(path), "description": "the site"}
    return await client.post(
        "/api/outbox/notify", json=body, headers={"X-Session-Key": "dashboard:chat-a"}
    )


@pytest.mark.asyncio
async def test_a_zips_card_says_so_and_it_is_only_ever_downloaded(tmp_path, outbox):
    """The chat keeps that nobody looked inside, and the file is handed out as bytes to keep: an
    attachment of no type, which the browser may not guess.

    Closest test: ``test_download_serves_media_with_content_type``, whose file the page shows."""
    packed = _zip()
    (outbox / "site.zip").write_bytes(packed)
    gateway = _gateway(tmp_path)
    with patch("personalclaw.sel.sel", return_value=MagicMock()):
        async with gateway.client as client:
            told = await _told(client, outbox / "site.zip")
            answer = await told.json()
            got = await client.get("/api/outbox/site.zip")
            body = await got.read()

    assert told.status == 200, answer
    assert (answer["shown"], answer["unchecked"]) == (True, True)
    (kept,) = _files_in(gateway)
    assert (kept["unchecked"], kept["content_type"]) == (True, "application/octet-stream")
    frames = [c.args[1] for c in gateway.state.broadcast_ws.call_args_list]
    assert [f["unchecked"] for f in frames if f.get("filename") == "site.zip"] == [True]

    assert (got.status, body) == (200, packed)
    assert got.headers["Content-Type"] == "application/octet-stream"
    assert got.headers["Content-Disposition"].startswith("attachment;")
    assert got.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.asyncio
async def test_the_gateway_looks_for_itself_whether_it_is_a_zip(tmp_path, outbox):
    """It takes nobody's word for it, the name's least of all: a page with an archive behind it is
    neither shown nor handed out, and one past the size limit is refused for that.

    Closest test: ``test_notify_still_rejects_non_utf8_text``, whose name promises text."""
    (outbox / "page.zip").write_bytes(b"<script>\xff</script>" + _zip())
    _too_large(outbox / "huge.zip")
    gateway = _gateway(tmp_path)
    with patch("personalclaw.sel.sel", return_value=MagicMock()):
        async with gateway.client as client:
            answers = {}
            for name in ("page.zip", "huge.zip"):
                told = await _told(client, outbox / name)
                got = await client.get(f"/api/outbox/{name}")
                answers[name] = (told.status, got.status)

    assert answers == {"page.zip": (400, 400), "huge.zip": (413, 413)}
    assert _files_in(gateway) == []


@pytest.mark.asyncio
async def test_a_file_that_was_read_says_nothing_of_the_kind(tmp_path, outbox):
    """Closest test: ``test_a_zips_card_says_so_and_it_is_only_ever_downloaded``, the exception."""
    (outbox / "totals.csv").write_text("city,total\nOslo,3\n")
    gateway = _gateway(tmp_path)
    with patch("personalclaw.sel.sel", return_value=MagicMock()):
        async with gateway.client as client:
            answer = await (await _told(client, outbox / "totals.csv")).json()

    (kept,) = _files_in(gateway)
    assert answer["unchecked"] is False and "unchecked" not in kept


@pytest.mark.parametrize(
    ("name", "linked", "kept_from_it"),
    [("site.zip", True, True), ("site.zip", False, False), ("totals.csv", True, False)],
    ids=["a zip and a channel", "a zip and none", "a text and a channel"],
)
@pytest.mark.asyncio
async def test_the_gateway_says_when_a_linked_channel_gets_none(
    tmp_path, outbox, name, linked, kept_from_it
):
    """Only the gateway knows whether a channel is linked, so the tool says of one what this says.

    Closest test: ``test_a_zip_is_not_offered_to_a_channel``, where the tool is told."""
    (outbox / name).write_bytes(_zip() if name.endswith(".zip") else b"city,total\nOslo,3\n")
    gateway = _gateway(tmp_path)
    gateway.state.channel_delivery = MagicMock() if linked else None
    with patch("personalclaw.sel.sel", return_value=MagicMock()):
        async with gateway.client as client:
            answer = await (await _told(client, outbox / name)).json()

    assert answer["kept_from_channel"] is kept_from_it
