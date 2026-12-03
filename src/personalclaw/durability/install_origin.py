"""Whether this home was a new install: decided once, at its first start, and stored.

Some defaults are for a new install only. An existing install, upgraded, keeps what it runs under
today, so nothing here may ever take an upgrade for a new install. The first start that finds no
decision makes one from what the home holds before that start writes anything into it:

* **new** when the home holds nothing but what may be there before any start: the provider keys a
  setup guide has the owner place first (``.env``), the lock this start claims the home with, and
  a lock or temporary file another start is holding (:data:`BEFORE_THE_FIRST_START`);
* **upgrade** for anything else. A home that any earlier start served holds its settings, its
  databases, its identity or its version stamp, so any of them, or anything this does not know,
  is an upgrade.

Two places decide, each before it writes into the home: the gateway's claim of the home
(``gateway_base.claim_home``, with the home's lock held and before its version stamp is written)
and ``personalclaw setup`` (before it writes the default agent into a ``config.json``). The
decision is made by one start at a time, which reads again once it has its turn, so of two starts
racing, the first one's decision is the one both read; and it is never made again, so a home that
later loses its ``config.json`` stays what it was decided to be. A stored decision that cannot be
read reads as an upgrade, the side that changes nothing, and :func:`status` says so where the
owner looks.

A new install's defaults are stored settings (:data:`NEW_INSTALL_SETTINGS`), written into its
``config.json`` by the start that decided it, once: Settings shows them as set, and the owner
changes or removes them there.
"""

from __future__ import annotations

import fcntl
import fnmatch
import json
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from personalclaw.config import new_install
from personalclaw.config.new_install import (
    FILE,
    NEW,
    NEW_INSTALL_DAILY_DOLLAR_CAP,
    NEW_INSTALL_SETTINGS,
    UPGRADE,
)

logger = logging.getLogger(__name__)

__all__ = [
    "BEFORE_THE_FIRST_START",
    "FILE",
    "LOCK",
    "NEW",
    "NEW_INSTALL_DAILY_DOLLAR_CAP",
    "NEW_INSTALL_SETTINGS",
    "UPGRADE",
    "decide",
    "forget",
    "held_before_the_first_start",
    "is_new",
    "origin",
    "status",
]

#: The lock a decider holds while it reads, decides and stores.
LOCK = "install-origin.lock"

#: What a home may hold before any start has served it, by top-level name (globs allowed): the
#: provider keys a setup guide places first, the decision itself, the lock a gateway's start claims
#: the home with before it decides, a lock, temporary file or log a start is holding, and the
#: folder metadata a file browser leaves. None of them is a setting, a store or an identity.
BEFORE_THE_FIRST_START: tuple[str, ...] = (
    ".env",
    FILE,
    "gateway.lock",
    "*.lock",
    "*.tmp",
    "*.log",
    "*.log.*",
    ".DS_Store",
)


def origin(home: Path | str | None = None) -> str:
    """This home's stored decision, :data:`NEW` or :data:`UPGRADE`; ``""`` when none is stored yet.
    It never decides: a reader that finds no decision reads the home as no start has served it."""
    return new_install.stored_origin(home)[0]


is_new = new_install.is_new


def status(home: Path | str | None = None) -> dict[str, str]:
    """The decision as the owner is shown it: ``origin`` (``""`` before any start decided), and
    ``problem`` when the stored decision could not be read and the home is held to an existing
    install's defaults for it."""
    decided, problem = new_install.stored_origin(home)
    return {"origin": decided, "problem": problem}


def held_before_the_first_start(home: Path) -> list[str]:
    """What *home* holds that no start had to write before deciding: empty for a new install."""
    if not home.is_dir():
        return []
    return sorted(
        child.name
        for child in home.iterdir()
        if not any(fnmatch.fnmatch(child.name, pattern) for pattern in BEFORE_THE_FIRST_START)
    )


def decide(home: Path | str | None = None, *, from_a_fixture: bool = False) -> str:
    """This home's decision: the stored one, or, when none is stored, one made now from what the
    home holds and stored once.

    A home a start seeds from a fixture next (*from_a_fixture*, ``gateway --seed``) is an existing
    install for that start, whatever it holds: its settings will be the fixture's, someone's own,
    and nothing of a new install's is written into them. That is final only once the seed is done
    (:func:`seeded`): the record keeps what the home was before the start
    (``new_install.UNTIL_SEEDED``), and a later start that finds it, the seed having failed or
    stopped, decides the home as it was then, so a fixture that never came leaves a new install
    new.

    Deciders take turns (:data:`LOCK`), and each reads again once it has its turn, so of two starts
    racing the second reads the first one's decision. A new install is seeded with its defaults by
    the start that stored the decision, and by no other. A decision that cannot be stored is an
    upgrade for this start, and the next start decides again."""
    where = new_install.home_of(home)
    decided, _problem = new_install.stored_origin(where)
    if decided and not new_install.unfinished_seed(where):
        return decided
    try:
        with _deciding(where):
            new_install.forget(where)
            decided, _problem = new_install.stored_origin(where)
            was = new_install.unfinished_seed(where)
            if decided and not was:
                return decided
            if was:
                # A start claimed this home for a fixture and its seed never finished: the home is
                # what it was before that start, whatever the failed seed left in it.
                held = [] if was == NEW else ["what it held before a seed that did not finish"]
            else:
                held = held_before_the_first_start(where)
            decided = UPGRADE if held else NEW
            if from_a_fixture:
                _store(where, UPGRADE, until_seeded=decided)
                logger.info("install origin: this home is seeded from a fixture: an upgrade")
                return UPGRADE
            _store(where, decided)
    except Exception:  # noqa: BLE001 - an undecided home is held to an upgrade's defaults
        logger.exception("install origin: the decision could not be stored; held as an upgrade")
        return UPGRADE
    logger.info(
        "install origin: this home is %s%s",
        "a new install" if decided == NEW else "an upgrade",
        "" if decided == NEW else f" (it holds {', '.join(held[:5])})",
    )
    if decided == NEW:
        _seed()
    return decided


@contextmanager
def _deciding(home: Path) -> Iterator[None]:
    """Hold this home's turn to decide: an exclusive ``flock`` on :data:`LOCK`, which every
    decider, in this process or another, waits for."""
    from personalclaw.durability.home_paths import open_lock

    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open_lock(home / LOCK) as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def seeded(home: Path | str | None = None) -> None:
    """The seed from a fixture that a start claimed *home* for is done: its decision, an existing
    install's, is final (:func:`decide`). Nothing for a home whose record is final already, or
    that has none."""
    where = new_install.home_of(home)
    if not new_install.unfinished_seed(where):
        return
    try:
        with _deciding(where):
            if new_install.unfinished_seed(where):
                _store(where, UPGRADE)
    except Exception:  # noqa: BLE001 - left unfinished, the next start decides it as it was
        logger.exception("install origin: the seeded home's decision could not be made final")


def _store(home: Path, decided: str, *, until_seeded: str = "") -> None:
    """Store *decided*, with this home's turn to decide held: written whole and renamed into place,
    owner-only (``atomic_write``), so a reader finds the record whole or not at all. With
    *until_seeded*, what the home was before a start that seeds it from a fixture (:func:`decide`).
    """
    from personalclaw.atomic_write import atomic_write
    from personalclaw.durability.home_paths import home_path

    target = home_path(home, FILE)
    record: dict[str, Any] = {"origin": decided, "decided_at": int(time.time())}
    if until_seeded:
        record[new_install.UNTIL_SEEDED] = until_seeded
    try:
        from personalclaw import __version__

        record["version"] = __version__
    except Exception:  # noqa: BLE001 - the version is a note, not the decision
        pass
    atomic_write(target, json.dumps(record, indent=2) + "\n", fsync=True, mode=0o600)
    new_install.remember(home, decided)


def _seed() -> None:
    """Write :data:`NEW_INSTALL_SETTINGS` into the new install's ``config.json``, each only where it
    is not set: whatever was set first, by the owner or a setup step, stands."""
    from personalclaw.config.transactions import mutate_config

    def _set_unset(document: dict[str, Any]) -> None:
        for dotted, value in NEW_INSTALL_SETTINGS.items():
            *parents, leaf = dotted.split(".")
            node = document
            for part in parents:
                child = node.get(part)
                if not isinstance(child, dict):
                    child = node[part] = {}
                node = child
            node.setdefault(leaf, value)

    try:
        mutate_config(_set_unset)
    except Exception:  # noqa: BLE001 - a new install that could not be seeded runs on fallbacks
        logger.exception("install origin: a new install's defaults could not be stored")


def stamp_note(home: Path) -> dict[str, str]:
    """What a version stamp says of the decision: that the home holds one
    (:data:`personalclaw.config.new_install.RECORDED`), so a record that goes missing after is
    read as a problem and never decided again (``new_install.stored_origin``). Every stamp writes
    it, a rollback's too, and once a stamp has said it every later one does, the record there or
    not: a stamp written after the record went missing still says the home held one."""
    from personalclaw.durability.home_paths import LinkInTheWay, home_path

    try:
        held = home_path(home, FILE).is_file()
    except (LinkInTheWay, OSError, ValueError):
        held = False
    held = held or new_install._stamp_says_recorded(home)
    return {new_install.STAMP_KEY: new_install.RECORDED} if held else {}


def forget() -> None:
    """Forget what this process read, so the next read is from the home: for a test that changes
    the home under one process."""
    new_install.forget()
