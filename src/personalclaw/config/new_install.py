"""What a new install starts with, and whether this home was one, as every layer may read it.

``durability.install_origin`` decides, once, at a home's first start, whether the home was a new
install, and stores the decision in the home (:data:`FILE`). This is the part of it the settings
themselves read: the defaults only a new install starts with (:data:`NEW_INSTALL_SETTINGS`) and the
stored decision (:func:`stored_origin`), so the loader can hold a new install's defaults on a read
of a ``config.json`` it cannot use (``config.loader.held_on_a_discarded_read``) without importing
the layer that decides.
"""

from __future__ import annotations

import json
import logging
import os
import stat
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

NEW = "new"
UPGRADE = "upgrade"

#: The stored decision, in the home.
FILE = "install-origin.json"

#: The home's version stamp (``gateway_base.VERSION_FILE``), and what a start writes in it once the
#: home holds a decision: a decision missing after that is a problem, not a home to decide again.
STAMP_FILE = "gateway.version.json"
STAMP_KEY = "install_origin"
RECORDED = "recorded"
#: What a home whose decision went missing is told.
MISSING = (
    f"{FILE} is missing, though this home's version stamp says it held one: whether it began as a "
    "new install is not decided again"
)

#: The daily dollar cap a new install starts with (``guardrails.budgets.max_dollars_per_day``).
NEW_INSTALL_DAILY_DOLLAR_CAP = 20.0

#: What a new install's ``config.json`` is seeded with, by dotted key. An existing install is never
#: seeded: what it does not set keeps reading the loader's fallback, as it does today.
NEW_INSTALL_SETTINGS: dict[str, Any] = {
    "guardrails.budgets.max_dollars_per_day": NEW_INSTALL_DAILY_DOLLAR_CAP,
    "agent.unattended_requires_verified_adapter": True,
}

#: The key of a record a start stored for a home it seeds from a fixture next: what the home was
#: before that start (:data:`NEW` or :data:`UPGRADE`), kept until the seed is done
#: (``install_origin.seeded``). Until then the home reads as an existing install, and a start that
#: finds the key, its seed never finished, decides the home as it was.
UNTIL_SEEDED = "until_seeded"

#: The decision each home read in this process, by its path: one read a process, as the decision
#: never changes once stored.
_READ: dict[str, tuple[str, str]] = {}


def home_of(home: Path | str | None) -> Path:
    """*home*, or this process's home when none is given, worked out without making it."""
    if home is not None:
        return Path(home)
    from personalclaw.config.loader import resolve_config_dir

    return resolve_config_dir()


def stored_origin(home: Path | str | None = None) -> tuple[str, str]:
    """``(decision, problem)`` for *home*: ``("", "")`` when no decision is stored, the stored one
    when it reads, and :data:`UPGRADE` with why when it is there and cannot be read. Read never
    through a link, and only from a file with no second name, as every read of the home's records
    is."""
    where = home_of(home)
    key = str(where)
    if key in _READ:
        return _READ[key]
    path = where / FILE
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        if not _stamp_says_recorded(where):
            return "", ""
        found = (UPGRADE, MISSING)
    except OSError as exc:
        found = (UPGRADE, f"{FILE} could not be read ({exc})")
    else:
        found = _decision_in(fd)
    if found[1]:
        logger.error(
            "install origin: %s, so this home is held to an existing install's defaults", found[1]
        )
    _READ[key] = found
    return found


def _stamp_says_recorded(home: Path) -> bool:
    """Whether *home*'s version stamp says it held a decision (:data:`STAMP_KEY`)."""
    try:
        fd = os.open(home / STAMP_FILE, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            stamp = json.loads(handle.read())
    except (ValueError, OSError):
        return False
    return isinstance(stamp, dict) and stamp.get(STAMP_KEY) == RECORDED


def _decision_in(fd: int) -> tuple[str, str]:
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        facts = os.fstat(handle.fileno())
        if not stat.S_ISREG(facts.st_mode) or facts.st_nlink > 1:
            return UPGRADE, f"{FILE} is not a file of this home's own"
        try:
            stored = json.loads(handle.read()).get("origin")
        except (ValueError, AttributeError, OSError):
            stored = None
    if stored in (NEW, UPGRADE):
        return stored, ""
    return UPGRADE, f"{FILE} does not say whether this home was a new install"


def unfinished_seed(home: Path | str | None = None) -> str:
    """What *home* was before a start that seeds it from a fixture claimed it (:data:`NEW` or
    :data:`UPGRADE`), while that seed is not done (:data:`UNTIL_SEEDED`); ``""`` for any other
    record, one that cannot be read, or none. Read as :func:`stored_origin` reads, never cached."""
    try:
        fd = os.open(home_of(home) / FILE, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return ""
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        facts = os.fstat(handle.fileno())
        if not stat.S_ISREG(facts.st_mode) or facts.st_nlink > 1:
            return ""
        try:
            was = json.loads(handle.read()).get(UNTIL_SEEDED)
        except (ValueError, AttributeError, OSError):
            return ""
    return was if was in (NEW, UPGRADE) else ""


def is_new(home: Path | str | None = None) -> bool:
    """Whether this home's stored decision is that it was a new install."""
    return stored_origin(home)[0] == NEW


def remember(home: Path | str, decided: str) -> None:
    """What a decider stored, so this process reads it without reading the file again."""
    _READ[str(home)] = (decided, "")


def forget(home: Path | str | None = None) -> None:
    """Forget what this process read (of *home*, or of every home), so the next read is from the
    file: for a decider that waited its turn, and a test that changes a home under one process."""
    if home is None:
        _READ.clear()
    else:
        _READ.pop(str(home), None)
