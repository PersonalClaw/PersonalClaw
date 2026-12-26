"""What the files the agent sends (``notify_attachment``) may hold, for the tool that sends one and
the gateway that shows it and hands it out.

A sent file is text, which each of them reads and holds back when something sensitive stands in
it. A zip archive is the one file PersonalClaw does not look inside. It is sent as it is, and every
surface says so: the tool's answer, the chat's card, and the download, which has no type of its own
(:data:`DOWNLOAD_TYPE`), so no page ever shows what the archive holds.
"""

from __future__ import annotations

from io import BytesIO
from zipfile import is_zipfile

#: The type a file nobody looked inside is handed out with: bytes to keep, of no kind a page shows.
DOWNLOAD_TYPE = "application/octet-stream"

#: How an archive begins: with its first file, or empty, with its end.
_STARTS = (b"PK\x03\x04", b"PK\x05\x06")


def is_zip(name: str, raw: bytes) -> bool:
    """Whether *raw* is a zip archive and *name* calls it one. An archive behind another file's
    first bytes is none, and a document that is a zip under another name does not say that it is
    one."""
    return name.lower().endswith(".zip") and raw.startswith(_STARTS) and is_zipfile(BytesIO(raw))
