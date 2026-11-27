"""Each capability of an app has its own switch and its own status (#3843).

An app's ``enabled`` is the master switch: an app that is off runs nothing. An app that is on runs
the capabilities switched on in its installed record (``InstalledApp.capabilities``,
``{id: {"on": true|false}}``):

* **At install** each capability is switched as its provider's ``startsOn`` says
  (:func:`initial`).
* **After that the switch is the owner's** (:func:`switch`, the ``…/capabilities/{id}/on`` and
  ``…/off`` routes). An update never changes it: a capability it renames keeps its switch, one it
  drops leaves the record, and one it adds starts off (:func:`after_update`).
* **A record written before the switches** has none, and its app runs every capability it
  declares (:func:`is_on`); the first switch or update writes them all down. A record whose
  switches are there but cannot be read runs none of them.

A capability that is off is not built (``app_runtime``), so it reads no settings and starts
nothing, and switching one builds or tears down that one alone.

What a capability is doing comes from one place, :func:`capability_status`: the requested state
(its switch) beside the effective one (``off``, ``needs_setup``, ``starting``, ``running``,
``failed``, ``unavailable``, ``blocked``) and the sentence that says why. ``GET /api/apps``, its
summary line (:func:`summary`), the Doctor and the switch routes' answers all read it.

A capability that is on but cannot act names its repair (:class:`Repair`): the sentence that says
what to do and the one action that does it (Retry, Check again, Switch on <the capability it
needs>, Open settings). Its own actions are refused until it runs, a scheduled job of it
included (``app_crons.start_job``); the repair, its switch and its settings stay usable.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from personalclaw import app_code
from personalclaw.apps.provider_config import NO_SWITCH_TYPES, STARTS_OFF_TYPES

if TYPE_CHECKING:
    from personalclaw.apps.manager import InstalledApp
    from personalclaw.apps.manifest import AppManifest
    from personalclaw.providers.registry import RegisteredProvider

logger = logging.getLogger(__name__)

OFF = "off"
NEEDS_SETUP = "needs_setup"
STARTING = "starting"
RUNNING = "running"
FAILED = "failed"
UNAVAILABLE = "unavailable"
BLOCKED = "blocked"
STATES = frozenset({OFF, NEEDS_SETUP, STARTING, RUNNING, FAILED, UNAVAILABLE, BLOCKED})


#: The repair actions a capability that cannot act names (#3843): build it again, measure again
#: whether it can run here, switch on a capability it needs, open its settings. Each stays usable
#: while the capability's own actions are refused, as do its switch and its settings.
RETRY = "retry"
RECHECK = "recheck"
SWITCH_ON = "switch_on"
SETTINGS = "settings"
REPAIR_KINDS = frozenset({RETRY, RECHECK, SWITCH_ON, SETTINGS})


@dataclass(frozen=True)
class Repair:
    """How the owner gets a capability that cannot act running: the sentence that says what to
    do, and the one action that does it (*kind*, its words *label*, and the *capability* it is
    for, which for a blocked one is the capability it needs)."""

    sentence: str
    kind: str
    label: str
    capability: str

    def to_wire(self) -> dict[str, Any]:
        return {
            "sentence": self.sentence,
            "action": {"kind": self.kind, "label": self.label, "capability": self.capability},
        }


@dataclass(frozen=True)
class CapabilityStatus:
    """What one capability was asked to do (``on``) and what it is doing (``state``), with the
    sentence that says why when it is not running as asked, and, while it cannot act though it
    is on, its *repair*."""

    on: bool
    state: str
    reason: str = ""
    repair: Repair | None = None

    def to_wire(self) -> dict[str, Any]:
        return {
            "on": self.on,
            "status": self.state,
            "reason": self.reason,
            "repair": self.repair.to_wire() if self.repair is not None else None,
        }


class SwitchRefused(Exception):
    """A switch :func:`switch` did not make: ``status`` is the HTTP answer, ``native`` says it
    was a native app's switch off (answered as the app's own disable is), and the message is the
    sentence to show."""

    def __init__(self, message: str, *, status: int, native: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.native = native


def _ids(manifest: AppManifest) -> list[str]:
    """*manifest*'s capability ids, or none when they cannot be told apart (the app is held off,
    ``capability_lifecycle.hold_off_reason``)."""
    try:
        return manifest.capability_ids()
    except ValueError:
        return []


def initial(manifest: AppManifest) -> dict[str, dict[str, bool]]:
    """The switches an install writes: each capability as its provider's ``startsOn`` says, and
    off for a type that always starts off (``STARTS_OFF_TYPES``)."""
    return {
        cid: {"on": provider.startsOn and provider.type not in STARTS_OFF_TYPES}
        for cid, provider in zip(_ids(manifest), manifest.all_providers())
        if provider.type not in NO_SWITCH_TYPES
    }


#: What a connection says while nothing that needs it is on.
CONNECTION_IDLE = "It runs while a capability that needs it is on."


def starts_on(manifest: AppManifest, capability: str) -> bool:
    """Whether *capability* is on once *manifest*'s app is installed, as :func:`initial` writes
    it. ``""`` names the app's own: on with the app."""
    return not capability or initial(manifest).get(capability, {}).get("on") is True


def is_on(meta: InstalledApp | None, capability: str) -> bool:
    """Whether *capability*'s switch is on in *meta*. A record with no switches (written before
    them) runs every capability; one with switches runs only those it switches on, so a map that
    could not be read, or names no switch for it, runs nothing."""
    if meta is None or meta.capabilities is None:
        return True
    return meta.capabilities.get(capability, {}).get("on") is True


def readable(meta: InstalledApp | None, capability: str) -> bool:
    """Whether *capability* has a switch *meta* can read. A record written before the switches
    has none to read and runs all, so it reads as readable; one with switches whose mark for
    *capability* is missing or could not be read does not: that capability stays off, and says
    so (:func:`unreadable_sentence`)."""
    return meta is None or meta.capabilities is None or capability in meta.capabilities


def unreadable_sentence(app_label: str) -> str:
    """What a capability whose switch cannot be read says about itself."""
    return (
        f"{app_label}'s capability switches couldn't be read, so they stay off until you "
        "switch them on."
    )


def switched_on(manifest: AppManifest) -> list[str]:
    """The ids of *manifest*'s capabilities that are switched on, from its installed record."""
    from personalclaw.apps.manager import _read_installed

    meta = _read_installed(manifest.name)
    return [cid for cid in _ids(manifest) if is_on(meta, cid)]


def after_update(meta: InstalledApp, before: list[str] | None, new: AppManifest) -> None:
    """Keep the owner's switches across an update from capabilities *before* to *new*'s: each
    capability *new* still declares keeps its switch, one it renames (``renamedFrom``) keeps the
    old id's, one it drops leaves the record, and one it adds starts off. A connection gets none,
    as at install (:func:`initial`). A record written before
    the switches had every capability on, and is written down that way first. With *before*
    unknown (``None``: the old manifest could not be read), the record's own switches are the
    earlier capabilities."""
    after = _ids(new)
    if not after:
        return
    if before is None:
        if meta.capabilities is None:
            # Nothing to tell an added capability by, so each runs as it did, on; but a type that
            # always starts off (a calendar) is written down off, to wait for the owner's yes.
            off = {cid for cid, p in zip(after, new.all_providers()) if p.type in STARTS_OFF_TYPES}
            if off:
                meta.capabilities = {
                    cid: {"on": cid not in off}
                    for cid, p in zip(after, new.all_providers())
                    if p.type not in NO_SWITCH_TYPES
                }
            return
        before = list(meta.capabilities)
    was = {cid: is_on(meta, cid) for cid in before if readable(meta, cid)}
    unread = set(before) - set(was)
    out: dict[str, dict[str, bool]] = {}
    for cid, provider in zip(after, new.all_providers()):
        if provider.type in NO_SWITCH_TYPES:
            continue  # a connection has no switch to keep: it runs while what needs it is on
        if cid in was:
            out[cid] = {"on": was[cid]}
            continue
        if cid in unread or unread.intersection(provider.renamedFrom):
            continue  # its switch could not be read: it stays without one, off, and says so
        inherited = [was[old] for old in provider.renamedFrom if old in was]
        out[cid] = {"on": inherited[0] if inherited else False}
    meta.capabilities = out


def switch(
    name: str, capability: str, on: bool, *, caller: str = "app_manager"
) -> CapabilityStatus:
    """Switch *name*'s *capability* on or off, and answer its status.

    The switch is written to the installed record first, then that one capability is built or
    torn down while the app runs; an app that is off keeps the switch and builds nothing until
    it is switched on. A native app is always on, so none of its capabilities is switched off.

    Raises :class:`SwitchRefused` for an app that is not installed, a capability it does not
    declare, an app whose capabilities cannot be told apart, and a native app's switch off."""
    from personalclaw.acp.cli_resolve import adapter_installs_allowed
    from personalclaw.apps import app_manager, capability_lifecycle
    from personalclaw.apps.manager import _now_iso, _read_installed, _write_installed, record_lock
    from personalclaw.providers.registry import get_provider_registry

    # The record is read under the lock every writer of it holds, so the app's own switch read
    # here is the one in force: a disable that runs first leaves this one building nothing.
    with record_lock(name):
        meta = _read_installed(name)
        manifest = app_manager._manifest_of(name)
        if meta is None or manifest is None or manifest.name != name:
            raise SwitchRefused(f"app {name!r} not installed", status=404)
        held = capability_lifecycle.hold_off_reason(manifest)
        if held:
            raise SwitchRefused(held, status=409)
        ids = _ids(manifest)
        if capability not in ids:
            raise SwitchRefused(f"{name!r} has no capability {capability!r}", status=404)
        if manifest.all_providers()[ids.index(capability)].type in NO_SWITCH_TYPES:
            raise SwitchRefused(
                f"{capability!r} has no switch: {CONNECTION_IDLE[0].lower()}{CONNECTION_IDLE[1:]}",
                status=409,
            )
        if not on and app_manager.is_native(name):
            who = manifest.displayName or name
            raise SwitchRefused(
                f"{who} is a native app: it ships with PersonalClaw and is always on, so it "
                "can't be turned off or removed.",
                status=409,
                native=True,
            )
        # Every switch as it reads, the one asked for set; one that could not be read stays
        # without a switch, off, until it is switched itself. A connection has none to write.
        types = {cid: p.type for cid, p in zip(ids, manifest.all_providers())}
        meta.capabilities = {
            cid: {"on": is_on(meta, cid)}
            for cid in ids
            if readable(meta, cid) and types[cid] not in NO_SWITCH_TYPES
        } | {capability: {"on": on}}
        meta.updatedAt = _now_iso()
        _write_installed(name, meta)
        registry = get_provider_registry()
        if not on:
            registry.disable(name, capability)
            rec = registry.get(name, capability)
            if rec is not None:
                rec.error, rec.needs_setup = "", False
        elif meta.enabled and not app_manager.enable_refusal(name):
            # Switching a capability on is the moment the owner said yes to it, as enabling the
            # app is: its provider may install the agent adapter it needs here.
            with adapter_installs_allowed():
                registry.enable(name, capability)
        app_manager._audit(
            "capability_on" if on else "capability_off",
            "ok",
            name,
            caller=caller,
            detail=capability,
        )
        return capability_status(
            name, capability, on=on, app_enabled=meta.enabled, app_label=meta.displayName or name
        )


def retry(name: str, capability: str, *, caller: str = "app_manager") -> CapabilityStatus:
    """Build *name*'s *capability* again after it failed, and answer its status: the repair
    action a failed capability names (:class:`Repair`). A connection is retried through what
    needs it: each capability of the app switched on and waiting on it is built again, and the
    first starts it.

    Raises :class:`SwitchRefused` for an app that is not installed or is off, a capability it
    does not declare, and one that has not failed (off, running, or waiting on another): only
    a failure is retried, so a retry never switches anything on."""
    from personalclaw.acp.cli_resolve import adapter_installs_allowed
    from personalclaw.apps import app_manager, capability_lifecycle
    from personalclaw.apps.manager import _read_installed, record_lock
    from personalclaw.providers.registry import get_provider_registry

    with record_lock(name):
        meta = _read_installed(name)
        manifest = app_manager._manifest_of(name)
        if meta is None or manifest is None or manifest.name != name:
            raise SwitchRefused(f"app {name!r} not installed", status=404)
        held = capability_lifecycle.hold_off_reason(manifest)
        if held:
            raise SwitchRefused(held, status=409)
        ids = _ids(manifest)
        if capability not in ids:
            raise SwitchRefused(f"{name!r} has no capability {capability!r}", status=404)
        label = meta.displayName or name
        status = capability_status(
            name,
            capability,
            on=is_on(meta, capability),
            app_enabled=meta.enabled,
            app_label=label,
            readable=readable(meta, capability),
        )
        connection = manifest.all_providers()[ids.index(capability)].type in NO_SWITCH_TYPES
        # A connection is retried whenever something switched on waits for it, failed or idle
        # (its repair names Retry either way, `_blocked_repair`); anything else only once failed.
        retriable = (connection and status.state != RUNNING) or status.state == FAILED
        if not retriable or not meta.enabled or app_manager.enable_refusal(name):
            phrase = (
                "is switched off"
                if status.state == OFF
                else _PHRASES.get(status.state, ("is running", ""))[0]
            )
            raise SwitchRefused(
                f"Only a capability that failed is retried; this one {phrase}.", status=409
            )
        registry = get_provider_registry()
        if connection:
            waiting = [
                rec.capability
                for rec in registry.list_for_app(name)
                if capability in rec.provider_config.needs
                and rec.capability
                and is_on(meta, rec.capability)
                and not rec.enabled
            ]
            if not waiting:
                raise SwitchRefused(
                    f"Nothing switched on needs it: {CONNECTION_IDLE[0].lower()}"
                    f"{CONNECTION_IDLE[1:]}",
                    status=409,
                )
            rec = registry.get(name, capability)
            if rec is not None:
                rec.error = ""
            with adapter_installs_allowed():
                for cid in waiting:
                    registry.enable(name, cid)
        else:
            with adapter_installs_allowed():
                registry.enable(name, capability)
        app_manager._audit("capability_retry", "ok", name, caller=caller, detail=capability)
        return capability_status(
            name,
            capability,
            on=is_on(meta, capability),
            app_enabled=meta.enabled,
            app_label=label,
        )


def status_of(name: str, capability: str) -> CapabilityStatus:
    """*name*'s *capability*'s status, its switch read from the installed record."""
    from personalclaw.apps.manager import _read_installed

    meta = _read_installed(name)
    return capability_status(
        name,
        capability,
        on=is_on(meta, capability),
        app_enabled=bool(meta and meta.enabled),
        app_label=(meta.displayName if meta is not None else "") or name,
        readable=readable(meta, capability),
    )


def _registration_owners(app: str, capability: str, kind: str, provider_type: str) -> list[str]:
    """The capabilities of *app* a registration its code made belongs to (#3843): the one whose
    build made it; else, for what serves a *provider_type* (a model type, a catalog), the app's
    model capabilities of that type (``model_provider_type``), those declaring *kind* when any
    do; else the capabilities that declare *kind*. None: the registration is the app's own."""
    from personalclaw.providers.registry import get_provider_registry, model_provider_type

    if capability:
        return [capability]
    recs = [rec for rec in get_provider_registry().list_for_app(app) if rec.capability]
    if provider_type:
        recs = [
            rec
            for rec in recs
            if rec.provider_config.type == "model" and model_provider_type(rec) == provider_type
        ]
        declaring = [rec for rec in recs if kind and kind in rec.provider_config.capabilities]
        return [rec.capability for rec in (declaring or recs)]
    return [rec.capability for rec in recs if kind and kind in rec.provider_config.capabilities]


def registration_refusal(
    app: str, capability: str, *, kind: str = "", provider_type: str = ""
) -> str:
    """Why a registration *app*'s code made does not act now, or ``""`` when it does (#3843).

    It acts while one of the capabilities it belongs to (:func:`_registration_owners`) is
    running: one a capability's build made while that capability is; one its modules made as
    they loaded while one serving its *kind* (and *provider_type*) is. One that belongs to none
    is the app's own and acts while the app's code is loaded. Held, it says which capability
    holds it and why, in the words its status gives."""
    owners = _registration_owners(app, capability, kind, provider_type)
    if not owners:
        return ""
    if not _has_installed_record(app):
        # No installed record here to switch it by (a CLI process or a harness that loads the
        # app's code without installing it): it acts as before the switches, and leaves with
        # its code (``app_code.release``). A record that is there but cannot be read is not
        # this: it reads off, and holds, as switches that cannot be read run nothing.
        return ""
    statuses = [(owner, status_of(app, owner)) for owner in owners]
    if any(status.state == RUNNING for _, status in statuses):
        return ""
    owner, status = statuses[0]
    if status.state == OFF and status.reason:
        return status.reason
    return _held_sentence(app, owner, status)


def _has_installed_record(app: str) -> bool:
    """Whether anything is at *app*'s installed record path here, readable as a record or not
    (a directory, a dangling link, a pipe, a path under a file): only a missing path is no
    record. A name that would escape the apps folder has none."""
    from personalclaw.apps.manager import INSTALLED_META_FILENAME, app_dir

    try:
        os.lstat(app_dir(app) / INSTALLED_META_FILENAME)
    except (FileNotFoundError, ValueError):
        return False
    except OSError:
        pass  # something is there that cannot be looked at: it holds through the read
    return True


def _held_sentence(app: str, capability: str, status: CapabilityStatus) -> str:
    from personalclaw.apps.manager import _read_installed
    from personalclaw.providers.registry import get_provider_registry

    meta = _read_installed(app)
    rec = get_provider_registry().get(app, capability)
    label = (rec.provider_config.label if rec is not None else "") or capability
    phrase = "is switched off" if status.state == OFF else _PHRASES[status.state][0]
    said = f"{(meta.displayName if meta else '') or app}'s {label} {phrase}"
    return f"{said}: {status.reason.rstrip('.')}." if status.reason else f"{said}."


def registration_acts(app: str, capability: str, kind: str) -> bool:
    """Whether a media scanner *app*'s code registered for *kind* acts now
    (:func:`registration_refusal`)."""
    return not registration_refusal(app, capability, kind=kind)


# Every registry below the app platform asks through app_code (llm types and catalogs, media
# catalogs). Read at call time, so a patched answer is the one asked.
app_code.set_refusal(
    lambda app, capability, **hints: registration_refusal(app, capability, **hints)
)


def capability_status(
    name: str,
    capability: str,
    *,
    on: bool,
    app_enabled: bool,
    app_label: str,
    readable: bool = True,
) -> CapabilityStatus:
    """The one reading of what *name*'s *capability* is doing, given its switch (*on*, and
    whether it could be *readable* at all) and the app's (*app_enabled*; *app_label* is the name
    the app goes by): every surface that says it reads this.

    ``off`` while either switch is off (the app's says so, and so does a switch that could not
    be read); then, from its record in the
    provider registry, ``running`` once built, ``needs_setup`` while an account field it requires
    is empty, ``failed`` with the sentence its build failed with, and ``starting`` until its
    build has run. ``unavailable`` wherever the availability check found it cannot run on this
    machine, with its reason."""
    from personalclaw.apps import app_manager
    from personalclaw.providers.registry import get_provider_registry

    if not app_enabled:
        return CapabilityStatus(on, OFF, f"{app_label} is switched off.")
    connection = get_provider_registry().get(name, capability)
    if connection is not None and connection.provider_config.type in NO_SWITCH_TYPES:
        return _connection_status(connection)
    if not readable:
        return CapabilityStatus(False, OFF, unreadable_sentence(app_label))
    if not on:
        return CapabilityStatus(False, OFF)
    registry = get_provider_registry()
    rec = registry.get(name, capability)
    if rec is None:
        return CapabilityStatus(
            True, FAILED, app_manager.enable_refusal(name) or "It is not loaded."
        )
    unavailable = _unavailable(rec)
    if unavailable:
        return CapabilityStatus(True, UNAVAILABLE, unavailable, _repair_of(rec, UNAVAILABLE))
    if rec.enabled:
        return CapabilityStatus(True, RUNNING)
    if rec.blocked:
        return CapabilityStatus(True, BLOCKED, rec.blocked, _blocked_repair(rec))
    if rec.needs_setup:
        return CapabilityStatus(True, NEEDS_SETUP, rec.error, _repair_of(rec, NEEDS_SETUP))
    if rec.error:
        return CapabilityStatus(True, FAILED, rec.error, _repair_of(rec, FAILED))
    return CapabilityStatus(True, STARTING)


def _label(rec: RegisteredProvider) -> str:
    return rec.provider_config.label or rec.capability or rec.name


def _repair_of(rec: RegisteredProvider, state: str, *, needed_by: str = "") -> Repair | None:
    """The repair for *rec* in *state*; *needed_by* set says it is for a capability that waits
    on *rec*, so the sentence and the action's words name *rec*."""
    cap, label = rec.capability or "", _label(rec)
    if state == FAILED:
        if needed_by:
            return Repair(
                f"Retry {label} once what stopped it is fixed.", RETRY, f"Retry {label}", cap
            )
        return Repair("Retry it once what stopped it is fixed.", RETRY, "Retry", cap)
    if state == UNAVAILABLE:
        what = f"what {label} needs" if needed_by else "what it needs"
        return Repair(
            f"Install {what} on this machine, then check again.", RECHECK, "Check again", cap
        )
    if state == NEEDS_SETUP:
        whose = f"{label}'s" if needed_by else "its"
        return Repair(f"Fill in {whose} settings.", SETTINGS, "Open settings", cap)
    if state == OFF:
        return Repair(f"Switch on {label}.", SWITCH_ON, f"Switch on {label}", cap)
    return None


def _blocked_repair(rec: RegisteredProvider) -> Repair | None:
    """What gets a blocked *rec* running: the repair of the capability it waits on, followed to
    the first one that is not itself waiting (the manifest refuses a cycle; the walk is bounded
    anyway). A connection that is not running is retried through what needs it."""
    from personalclaw.providers.registry import get_provider_registry

    registry = get_provider_registry()
    seen: set[str] = set()
    while rec.capability not in seen:
        seen.add(rec.capability or "")
        need = next(
            (
                n
                for n in (registry.get(rec.name, cid) for cid in rec.provider_config.needs)
                if n is not None and not n.enabled
            ),
            None,
        )
        if need is None:
            return None
        if _unavailable(need):
            return _repair_of(need, UNAVAILABLE, needed_by=rec.capability or "")
        if need.blocked:
            rec = need
            continue
        if need.needs_setup:
            return _repair_of(need, NEEDS_SETUP, needed_by=rec.capability or "")
        if need.error or need.provider_config.type in NO_SWITCH_TYPES:
            return _repair_of(need, FAILED, needed_by=rec.capability or "")
        return _repair_of(need, OFF, needed_by=rec.capability or "")
    return None


def _connection_status(rec: RegisteredProvider) -> CapabilityStatus:
    """A connection's status, which no switch decides: running while it is built for what needs
    it, failed with the sentence its start failed with, else off and waiting to be needed."""
    if rec.enabled:
        return CapabilityStatus(True, RUNNING)
    if rec.error:
        # Retried through what needs it: the first of them switched on starts it again.
        return CapabilityStatus(False, FAILED, rec.error, _repair_of(rec, FAILED))
    return CapabilityStatus(False, OFF, CONNECTION_IDLE)


def _unavailable(rec: RegisteredProvider) -> str:
    """The reason the availability check last gave for *rec* not running on this machine, or
    ``""``. Read as measured: a status read schedules no check."""
    from personalclaw.providers.availability import UNAVAILABLE as MEASURED_UNAVAILABLE
    from personalclaw.providers.availability import get_availability_board

    answer = get_availability_board().peek(rec.name, rec.provider_config.implementation)
    if answer is None or answer.state != MEASURED_UNAVAILABLE:
        return ""
    return answer.reason


#: Each state's words after the capabilities' labels: one capability, then several.
_PHRASES = {
    OFF: ("is off", "are off"),
    STARTING: ("is starting", "are starting"),
    NEEDS_SETUP: ("needs setup", "need setup"),
    FAILED: ("failed", "failed"),
    UNAVAILABLE: ("is unavailable", "are unavailable"),
    BLOCKED: ("is blocked", "are blocked"),
}


def summary(app_label: str, rows: list[tuple[str, CapabilityStatus]], *, app_enabled: bool) -> str:
    """The app's one line about its capabilities, from each one's label and status:
    ``2 of 3 capabilities running · Inbox failed: the token was refused``. Capabilities in one
    state for one reason are named together, so a reason about the whole app (its switches
    could not be read) is said once."""
    if not app_enabled:
        return f"{app_label} is switched off."
    running = sum(1 for _, status in rows if status.state == RUNNING)
    noun = "capability" if len(rows) == 1 else "capabilities"
    parts = [f"{running} of {len(rows)} {noun} running"]
    groups: dict[tuple[str, str], list[str]] = {}
    for label, status in rows:
        if status.state != RUNNING:
            groups.setdefault((status.state, status.reason), []).append(label)
    for (state, reason), labels in groups.items():
        named = labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} and {labels[-1]}"
        phrase = f"{named} {_PHRASES[state][len(labels) > 1]}"
        parts.append(f"{phrase}: {reason}" if reason else phrase)
    return " · ".join(parts)
