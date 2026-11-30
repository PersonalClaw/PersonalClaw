"""What a replace restore gives back of the owner's trust, said, and kept to this home's.

A replace restore holds back the owner's grants until the owner gives a fresh yes here
(``snapshot._extra_restore_paths``: ``grants/`` and ``owner_grants`` never travel). Two stores
grant the same kind of authority and travel all the same, because each is the owner's own state:

* each project folder's Trust decision (``project_trust.json``: Trust runs a project's scripts);
* each chat channel's sender trust (``entity_settings/channel_trust.json``): its allowed senders,
  its tracked groups, its paired owner, and its direct-message and group policies;
* each autonomy rung the owner granted an action type by hand (``autonomy_rungs.json``).

Restoring an older snapshot could undo a revocation made since (a removed sender allowed again, an
earlier owner back, a folder trusted again), and a snapshot from another home brought that home's
trust with it, all reported as no more than "stores". So, before anything is written:

* a snapshot of this home's own (it names this home and carries this home's audit key,
  :func:`is_this_homes`) gives its trust back, and each grant it gives back that the home does not
  hold now is named (:func:`given_back`);
* a snapshot from another home, or one that names no home, is narrowed to what this home already
  grants (:func:`keep_to_this_homes`): the snapshot's copies of the two stores are rewritten in the
  restore's own staging folder, and each grant left out is named with how to give it again here.

A dry run names the same, and writes nothing. From another home's snapshot, the lifecycle hooks
and the settings it brings back as they were are named too (:func:`comes_back_as_it_was`).
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

PROJECT_TRUST = "project_trust.json"
CHANNEL_TRUST = "entity_settings/channel_trust.json"
AUTONOMY = "autonomy_rungs.json"
#: The stores this module reads and narrows, for a dry run's copy of them.
STORES = (PROJECT_TRUST, CHANNEL_TRUST, AUTONOMY)
#: The audit log's key a snapshot carries (``snapshot.CORE_FILES["security"]``).
AUDIT_KEY = "sel_hmac.key"
HOOKS = "hooks.json"
CONFIG = "config.json"

#: Each policy, strictest first: a value later in its list lets more people in.
_DM = ("owner_only", "pairing", "open")
_GROUP = ("off", "tracked_only")

AGAIN_PROJECT = "Trust it again here when PersonalClaw asks about the folder."
AGAIN_CHANNEL = "Give it again on the channel's Configure page here."
AGAIN_AUTONOMY = "Grant it again in Settings › Security › Guardrails here."


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _live(home: Path, rel: str) -> dict[str, Any]:
    """The home's store *rel*, read through the home's link check; ``{}`` for none."""
    from personalclaw.durability import home_paths

    try:
        return _read(home_paths.export_path(home, rel))
    except (home_paths.LinkInTheWay, ValueError):
        return {}


def _trusted(record: Any) -> bool:
    return isinstance(record, dict) and record.get("trusted") is True


def _project_grants(snap: dict[str, Any], live: dict[str, Any]) -> list[str]:
    return [
        f"Trust for the project folder {folder}"
        for folder, record in sorted(snap.items())
        if _trusted(record) and not _trusted(live.get(folder))
    ]


def _record(store: dict[str, Any], provider: str) -> dict[str, Any]:
    from personalclaw.channel_trust import _provider_record

    return _provider_record(store, provider)


def _named(entries: Any, key: str) -> str:
    meta = entries.get(key) if isinstance(entries, dict) else None
    name = str(meta.get("name") or "") if isinstance(meta, dict) else ""
    return f"{name} ({key})" if name else key


def _paired(record: dict[str, Any]) -> str:
    owner = record.get("owner")
    return (
        str(owner.get("id") or "")
        if isinstance(owner, dict) and owner.get("how") == "paired"
        else ""
    )


def _looser(scale: tuple[str, ...], value: Any, than: Any) -> bool:
    rank = {name: i for i, name in enumerate(scale)}
    return rank.get(str(value), len(scale)) > rank.get(str(than), len(scale))


def _channel_grants(snap: dict[str, Any], live: dict[str, Any]) -> list[str]:
    said: list[str] = []
    for provider in sorted(k for k in snap if isinstance(snap.get(k), dict)):
        s, h = _record(snap, provider), _record(live, provider)
        for key in sorted(set(s["allowed_senders"] or {}) - set(h["allowed_senders"] or {})):
            said.append(f"{provider}: lets {_named(s['allowed_senders'], key)} talk to the agent")
        for key in sorted(set(s["tracked_channels"] or {}) - set(h["tracked_channels"] or {})):
            said.append(f"{provider}: answers in the group {_named(s['tracked_channels'], key)}")
        owner = _paired(s)
        if owner and owner != _paired(h):
            said.append(f"{provider}: makes {owner} its owner")
        if _looser(_DM, s["policies"].get("dm"), h["policies"].get("dm")):
            said.append(f"{provider}: direct messages policy {s['policies'].get('dm')}")
        if _looser(_GROUP, s["policies"].get("group"), h["policies"].get("group")):
            said.append(f"{provider}: groups policy {s['policies'].get('group')}")
    return said


def _rank(record: Any) -> int:
    from personalclaw.guardrails.autonomy import rung_rank

    return rung_rank(str(record.get("rung") or "")) if isinstance(record, dict) else -1


def _rung_grants(snap: dict[str, Any], live: dict[str, Any]) -> list[str]:
    return [
        f"Autonomy for {key}: {record.get('rung')}"
        for key, record in sorted(snap.items())
        if _rank(record) >= 0 and _rank(record) > _rank(live.get(key))
    ]


def _narrow_rungs(snap: dict[str, Any], live: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, record in snap.items():
        if _rank(record) <= _rank(live.get(key)):
            out[key] = record
        elif key in live:
            out[key] = live[key]
    return out


def is_this_homes(snap: Path, home: Path) -> bool:
    """Whether the snapshot staged at *snap* carries *home*'s own audit key (:data:`AUDIT_KEY`),
    the test the audit log's merge reads it by: with the home it names, what makes it this home's
    own. One without it, or a home without one, is not."""
    from personalclaw.durability import home_paths

    try:
        mine = home_paths.export_path(home, AUDIT_KEY).read_bytes()
        theirs = (snap / AUDIT_KEY).read_bytes()
    except (home_paths.LinkInTheWay, ValueError, OSError):
        return False
    return bool(mine) and mine == theirs


def comes_back_as_it_was(
    snap: Path, wanted: Callable[[str], bool] = lambda _rel: True
) -> list[str]:
    """What another home's snapshot staged at *snap* brings back as that home had it, which this
    module does not narrow: its lifecycle hooks (:data:`HOOKS`) and its settings (:data:`CONFIG`),
    each with where to look it over here."""
    said: list[str] = []
    if wanted(HOOKS) and (snap / HOOKS).is_file():
        hooks = _read(snap / HOOKS).get("hooks")
        count = len(hooks) if isinstance(hooks, (list, dict)) else 0
        if count:
            said.append(
                f"{count} lifecycle hook{'s' if count != 1 else ''}, switched on or off as that "
                "home had them. Look them over on the Triggers page here."
            )
    if wanted(CONFIG) and (snap / CONFIG).is_file():
        said.append(
            "Settings as that home had them, its permission settings included. Look them over "
            "in Settings here."
        )
    return said


def given_back(
    snap: Path, home: Path, wanted: Callable[[str], bool] = lambda _rel: True
) -> list[str]:
    """Each grant of the owner's trust the snapshot staged at *snap* holds that *home* does not:
    what a replace restore of it gives back. *wanted* says which of the two stores the restore
    writes (its components)."""
    said: list[str] = []
    if wanted(PROJECT_TRUST) and (snap / PROJECT_TRUST).is_file():
        said += _project_grants(_read(snap / PROJECT_TRUST), _live(home, PROJECT_TRUST))
    if wanted(CHANNEL_TRUST) and (snap / CHANNEL_TRUST).is_file():
        said += _channel_grants(_read(snap / CHANNEL_TRUST), _live(home, CHANNEL_TRUST))
    if wanted(AUTONOMY) and (snap / AUTONOMY).is_file():
        said += _rung_grants(_read(snap / AUTONOMY), _live(home, AUTONOMY))
    return said


def _narrow_projects(snap: dict[str, Any], live: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for folder, record in snap.items():
        if _trusted(record) and not _trusted(live.get(folder)):
            if folder in live:
                out[folder] = live[folder]
            continue
        out[folder] = record
    return out


def _stricter(scale: tuple[str, ...], a: Any, b: Any) -> str:
    return str(b) if _looser(scale, a, b) else str(a)


def _narrow_channels(snap: dict[str, Any], live: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for provider, raw in snap.items():
        if not isinstance(raw, dict):
            continue
        s, h = _record(snap, provider), _record(live, provider)
        record = dict(s)
        for key in ("allowed_senders", "tracked_channels"):
            held = h[key] if isinstance(h[key], dict) else {}
            theirs = s[key] if isinstance(s[key], dict) else {}
            record[key] = {k: v for k, v in theirs.items() if k in held}
        if _paired(s) != _paired(h):
            record["owner"] = h["owner"]
        # A code another home gave out is no code of this home's to redeem.
        record["pairing"] = h["pairing"]
        record["owner_pairing"] = h["owner_pairing"]
        record["policies"] = {
            "dm": _stricter(_DM, s["policies"].get("dm"), h["policies"].get("dm")),
            "group": _stricter(_GROUP, s["policies"].get("group"), h["policies"].get("group")),
        }
        out[provider] = record
    return out


def _rewrite(path: Path, data: dict[str, Any]) -> None:
    from personalclaw.atomic_write import atomic_write

    atomic_write(path, json.dumps(data, indent=2, sort_keys=True))


def keep_to_this_homes(
    snap: Path, home: Path, wanted: Callable[[str], bool] = lambda _rel: True
) -> list[str]:
    """Narrow the snapshot staged at *snap*, another home's or one that names none, to the trust
    *home* already grants: rewrites the staging folder's copies of the two stores, and returns
    each grant it left out, with how to give it again here. Writes nothing in *home*."""
    said: list[str] = []
    if wanted(PROJECT_TRUST) and (snap / PROJECT_TRUST).is_file():
        theirs, mine = _read(snap / PROJECT_TRUST), _live(home, PROJECT_TRUST)
        said += [f"{line}. {AGAIN_PROJECT}" for line in _project_grants(theirs, mine)]
        _rewrite(snap / PROJECT_TRUST, _narrow_projects(theirs, mine))
    if wanted(CHANNEL_TRUST) and (snap / CHANNEL_TRUST).is_file():
        theirs, mine = _read(snap / CHANNEL_TRUST), _live(home, CHANNEL_TRUST)
        said += [f"{line}. {AGAIN_CHANNEL}" for line in _channel_grants(theirs, mine)]
        _rewrite(snap / CHANNEL_TRUST, _narrow_channels(theirs, mine))
    if wanted(AUTONOMY) and (snap / AUTONOMY).is_file():
        theirs, mine = _read(snap / AUTONOMY), _live(home, AUTONOMY)
        said += [f"{line}. {AGAIN_AUTONOMY}" for line in _rung_grants(theirs, mine)]
        _rewrite(snap / AUTONOMY, _narrow_rungs(theirs, mine))
    return said


def on_replace(
    snap: Path,
    pc: Path,
    selected: Callable[[str], bool],
    held_from: str,
    narrow: Callable[..., list[str]],
) -> tuple[list[str], list[str], list[str]]:
    """What a replace of *snap* into *pc* does with the owner's trust, over the stores the restore
    writes (*selected*): ``(given back, left out, back as it was)``. Its own (it names this home
    and carries this home's audit key) gives its trust back; any other is narrowed by *narrow* (the
    staging folder's stores, or a dry run's copy of them), and what it brings back as that home had
    it is named."""
    from personalclaw.triggers import restore_hold

    if held_from == restore_hold.THIS_HOME and is_this_homes(snap, pc):
        return given_back(snap, pc, selected), [], []
    return [], narrow(snap, pc, selected), comes_back_as_it_was(snap, selected)


def say_what_comes_back(
    snap: Path, pc: Path, selected: Callable[[str], bool], home_named: str
) -> None:
    """A replace's dry run: the owner's trust the restore would give back, or leave out of another
    home's snapshot (the one *home_named*), as the restore itself says it, and nothing written:
    the narrowing runs on a copy of the stores."""
    from personalclaw.triggers import restore_hold

    def on_a_copy(staged: Path, home: Path, selected: Callable[[str], bool]) -> list[str]:
        with tempfile.TemporaryDirectory() as copy_str:
            copy = Path(copy_str)
            for rel in STORES:
                if (staged / rel).is_file():
                    (copy / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(staged / rel, copy / rel)
            return keep_to_this_homes(copy, home, selected)

    held_from = restore_hold.origin(home_named, pc)
    say(*on_replace(snap, pc, selected, held_from, on_a_copy), would=True)


def say(
    given: list[str], left_out: list[str], as_it_was: list[str], *, would: bool = False
) -> None:
    """Say what a replace did, or would do (*would*), with the owner's trust
    (:func:`on_replace`)."""
    for line in given:
        print(f"  🔑 {'Would give' if would else 'Gave'} back: {_shown(line)}")
    for line in left_out:
        print(f"  🔒 {'Would leave' if would else 'Left'} out, from another home: {_shown(line)}")
    for line in as_it_was:
        said = "Would come back as it was" if would else "Back as it was"
        print(f"  ↩️  {said}, from another home: {_shown(line)}")


def _shown(value: object) -> str:
    """*value*, which PersonalClaw did not write, as the terminal is given it (terminal_text)."""
    from personalclaw.security import terminal_text

    return terminal_text(str(value))
