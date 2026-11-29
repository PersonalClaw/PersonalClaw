"""The look a browser opens this install on when it has no look of its own saved.

A new install opens on Auto, the system's light or dark. An install that ran a release from before
that rule keeps opening on Dark, the default it always had, so no one's look changes under them:
a browser that saved nothing yet (a new one, a cleared one, the desktop app's gateway on a new
port) still opens the way this install always did.

The rule is settled once, at the first start of a release that has it, and kept in
``appearance_start.json`` beside the update run state. That run state is how it tells the two
apart: every release since 0.3.0 writes it at each start (``self_update.record_running_version``),
so an install that has one ran before, and a new one has none until its own first start writes it.
:func:`settle` therefore runs before that write (``lifecycle_hooks``). The page gets the answer as
a meta tag the gateway stamps into ``index.html`` (:func:`inject_meta`), which the inline script
there and ``web/src/app/theme.tsx`` read before they fall back to Auto.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)

FILENAME = "appearance_start.json"
META = "pclaw-start-mode"
MODES = ("auto", "dark")

# An answer a failed write could not keep, by the config folder it is for, so this process still
# serves it. Keyed by the folder, not one value: a process that serves one home holds one entry, and
# a test that moves the home never reads another home's answer.
_unkept: dict[Path, str] = {}


def _path() -> Path:
    from personalclaw.config.loader import config_dir

    return config_dir() / FILENAME


def _read(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    mode = data.get("mode") if isinstance(data, dict) else None
    return mode if mode in MODES else ""


def settle() -> str:
    """Settle this install's start mode once, keep it, and return it. Never raises.

    Kept already: that. Otherwise "dark" when the update run state names a version (the install
    ran a release before this one), else "auto". A failed write still answers, for this process.
    """
    path = _path()
    kept = _read(path)
    if kept:
        return kept
    from personalclaw import self_update

    mode = "dark" if str(self_update.read_run_state().get("version") or "") else "auto"
    try:
        from personalclaw.atomic_write import atomic_write

        atomic_write(path, json.dumps({"mode": mode, "settled_at": time.time()}, indent=2) + "\n")
    except Exception:
        logger.debug("could not keep the start appearance", exc_info=True)
        _unkept[path] = mode
    return mode


def current() -> str:
    """The settled start mode; "" before anything settled it. Read from its file at each call, a
    small read beside the document's own (``handlers.core.index``), so nothing is held in the
    process that a later home could read."""
    path = _path()
    return _read(path) or _unkept.get(path, "")


def inject_meta(html: str, mode: str) -> str:
    """Add the start mode's meta tag to *html*, first in ``<head>``, before the inline script that
    reads it. A no-op with no mode, on a document that has one already, and on one with no
    ``<head>``, which is served unchanged."""
    # The tag itself, not the bare name: index.html's inline script names the tag to read it, so
    # a document that merely mentions it has none yet.
    if mode not in MODES or f'<meta name="{META}"' in html:
        return html
    head = html.find("<head>")
    if head < 0:
        return html
    at = head + len("<head>")
    return f'{html[:at]}<meta name="{META}" content="{mode}">{html[at:]}'
