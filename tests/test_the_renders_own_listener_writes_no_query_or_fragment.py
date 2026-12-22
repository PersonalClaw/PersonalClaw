"""A connection to the render's own listener is written to the log with no query or fragment.

The render's browser has a network of its own for anything its routes miss: a listener on 127.0.0.1
that refuses every connection and audits the first line it was sent (``web.render._dead_end``). Any
program on this machine may connect to it, not only the browser, so that line may name its target in
origin form (``GET /p?token=... HTTP/1.1``), with no scheme for the log's reader to find it by. The
line is masked as it is written: each query value and the fragment of every part of it, in the
reader's mask text, so the stored row holds none of them. Driven by a client on loopback, against
the listener itself.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest

from personalclaw.net.policy import STRICT
from personalclaw.owner_only import AUDIT_LOG
from personalclaw.web import render

pytestmark = pytest.mark.quick

#: What a connection may say first, by its form, with a query value and a fragment to fill in.
_LINES = {
    "a target in origin form": "GET /p?token={0}#{1} HTTP/1.1",
    "a target in absolute form": "GET http://elsewhere.example/p?token={0}#{1} HTTP/1.1",
    "a line that is no request": "/p?{0}#{1}",
}

#: The line each form is stored as: the reader's mask text in place of each value.
_STORED = {
    form: line.format("[REDACTED: url query]", "[REDACTED: url fragment]")
    for form, line in _LINES.items()
}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home of the test's own, which the log is written in."""
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    import personalclaw.config.loader as cfg

    monkeypatch.setattr(cfg, "config_dir", lambda: tmp_path)
    return tmp_path


async def _said_to_the_listener(line: str) -> None:
    """*line* sent to a render's listener, which writes its row and closes the connection."""
    listener = await render._dead_end(STRICT)
    try:
        port = listener.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(line.encode("latin-1") + b"\r\nHost: x\r\n\r\n")
        await writer.drain()
        await reader.read(100)  # b"" once the listener has written its row and closed
        writer.close()
    finally:
        listener.close()
        await listener.wait_closed()


def _stored(home: Path) -> tuple[list[str], bytes]:
    """The lines the listener's rows in the log name, and every byte the home holds."""
    rows = [json.loads(line) for line in (home / AUDIT_LOG).read_text().splitlines() if line]
    lines = [
        str(row.get("resources", ""))
        for row in rows
        if str(row.get("caller_identity", "")).startswith("web.render")
    ]
    held = b"".join(path.read_bytes() for path in sorted(home.rglob("*")) if path.is_file())
    return lines, held


# closest: test_the_browsers_own_network_is_a_listener_of_the_renders_own (tests/test_every_request_a_rendered_page_makes_is_guarded.py); not extended because that one drives a whole render with a stand-in browser to show the listener refuses and audits, and here the line any program sends the listener is shown masked in the stored row  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize("form", list(_LINES))
async def test_the_stored_row_holds_no_query_value_or_fragment(home: Path, form: str) -> None:
    token, fragment = uuid4().hex[:16], uuid4().hex[:16]

    await _said_to_the_listener(_LINES[form].format(token, fragment))

    lines, held = _stored(home)
    assert lines == [_STORED[form]]
    assert token.encode() not in held, "the query value is nowhere in the home"
    assert fragment.encode() not in held, "the fragment is nowhere in the home"


# closest: test_the_stored_row_holds_no_query_value_or_fragment (this file); not extended because that one shows the mask holds, and this one that the stored row keeps both values once the mask is taken away  # noqa: E501
@pytest.mark.asyncio
async def test_without_the_mask_the_values_are_stored(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(render, "_request_line_masked", lambda line: line)
    token, fragment = uuid4().hex[:16], uuid4().hex[:16]

    await _said_to_the_listener(_LINES["a target in origin form"].format(token, fragment))

    lines, held = _stored(home)
    assert lines == [f"GET /p?token={token}#{fragment} HTTP/1.1"]
    assert token.encode() in held and fragment.encode() in held
