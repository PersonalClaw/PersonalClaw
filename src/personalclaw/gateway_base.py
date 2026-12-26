"""The ONE owner of "where is THIS instance's gateway".

Every child of a gateway — the ``personalclaw-core`` MCP server, a sandboxed cron
script, an ACP CLI's MCP subprocess — has to know the API base to reach the gateway
that spawned it. Before this module each of them worked that out for itself from
``dashboard.url`` (via ``parse_dashboard_url``) or from ``config.loader.DASHBOARD_PORT``,
and **both** fall back to the fixed ``_DEFAULT_PORT`` of ``10000``.

Why that is not a hang but a cross-instance leak (#2539). ``dashboard.url`` is ``""``
in a default config, and neither ``--port N`` nor ``--port auto`` writes it. So a
gateway bound to port N spawned children addressed to ``10000`` — and *something is
listening there*: in a multi-gateway setup that is a DIFFERENT instance, with its own
home, config and state. Measured end to end on two isolated homes: instance B (home
``…/homeB``, bound ``127.0.0.1:10771``) fired a ``run-script`` action whose
``ctx.notify()`` was **persisted into instance A's** ``notifications.jsonl`` (home
``…/homeA``, bound ``127.0.0.1:10772``) while B's own notification store stayed empty.
The child reported ``{'ok': True}``. Nothing warned. A reading tool in that position is
a cross-instance information leak; a writing tool corrupts another instance's state, and
the request carries this home's ``.local_secret`` to the stranger on the way.

The shape of the fix, and why it is a shape and not a patch:

* **One source of truth.** The only authoritative answer is the socket the gateway
  ACTUALLY bound — known to the gateway and to nothing else. :func:`publish` is called
  once, after bind, with that port; every reader goes through :func:`resolve_port`.
  Two independently-derived answers that can disagree IS the defect, so no second
  resolution path is added: ``parse_dashboard_url`` keeps its (unchanged) job of
  deciding what the server should BIND, and stops being consulted about where a child
  should CONNECT.
* **Fail closed, and fail fast.** When the base cannot be resolved this REFUSES, loudly,
  naming every source it consulted. It never substitutes ``10000``. Failing open on a
  security-critical operation is the pitfall to avoid, and a system should fail fast
  rather than hang indefinitely on a timeout — the old default violated both at once,
  silently delivering the request to whatever stranger occupied the port while the
  observable symptom was a hang.

Resolution order — three projections of ONE fact, never a guess:

1. ``PERSONALCLAW_PORT`` — the gateway's own export of its bound port into its process
   environment, inherited by every child it spawns (and the documented dev override).
2. the per-home runtime record written by :func:`publish`, when the pid it names is
   still alive. This covers a child whose environment was rebuilt from an allowlist and
   a helper the gateway did not spawn itself. Being INSIDE the home, it can never name
   another instance's gateway; being pid-checked, a crashed instance's record is not
   trusted.
3. an EXPLICIT port in ``dashboard.url`` — the operator's own declaration.

then refuse. ``_DEFAULT_PORT`` is deliberately unreachable from here.

A command run for a home (``personalclaw token`` and the rest) is no child: nothing it inherits
names its gateway, so it asks :mod:`personalclaw.home_gateway`, which reads the same record (or
the port the command was given) and, before any credential is sent, asks the gateway answering
there which home it serves.

One gateway serves a home (:func:`claim_home`). Before a gateway does anything else it takes its
home's claim, a lock on ``gateway.lock`` in the home, and it holds it until it exits. A start on a
home whose claim another process holds ends there, before it seeds, binds, publishes or writes the
local secret, and names the gateway that serves the home. The record says where a gateway listens;
the claim says whether one serves the home at all, so a record whose process is gone, or whose
lock nobody holds, stops no start.

The claim also holds the home to the newest PersonalClaw that has served it (:data:`VERSION_FILE`).
An older version reads the newer one's files and writes them back in its own older shapes, so it
could lose what the newer one saved: its start ends at the claim too, naming both versions, unless
it is told the rollback is meant (:data:`ROLL_BACK_ENV`).
"""

from __future__ import annotations

import fcntl
import io
import json
import logging
import os
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

#: The environment variable carrying the bound port to a child. Written by
#: :func:`publish`, read first by :func:`resolve_port`, and allowlisted for sandboxed
#: children in ``sandbox.CHILD_ENV_BASE_NAMES``.
PORT_ENV = "PERSONALCLAW_PORT"

#: Per-home record of the socket the gateway actually bound. Lives under the home, so it
#: cannot name a different instance's gateway however stale it gets.
RUNTIME_FILE = "gateway.runtime.json"

#: The lock a gateway holds on its home for as long as it runs (:func:`claim_home`). An empty
#: file, never deleted: removing it would let a second gateway lock a new file of that name while
#: the first still holds the old one.
LOCK_FILE = "gateway.lock"

#: The exit status of a start refused because another gateway already serves its home. A status of
#: its own, so what started it (the desktop, a service manager, ``personalclaw run``, a script) can
#: tell it from a start that failed (1) and from a command line that could not be read (2).
HOME_SERVED_EXIT = 3

#: The newest PersonalClaw that has served this home, kept by the claim (:func:`claim_home`):
#: ``{"newest": "<version>", "at": <epoch seconds>}``, ``"rolled_back_from"`` once a start
#: rolled the home back on purpose, and ``"install_origin"`` once the home holds its new-install
#: decision (``durability.install_origin.stamp_note``), in every stamp after. Carried by a
#: snapshot and a replace restore, since it describes the data that comes back with it, and never
#: by a sync or a merge.
VERSION_FILE = "gateway.version.json"

#: The exit status of a start refused because a newer PersonalClaw has served its home: a status of
#: its own, so what started it (the desktop, a service manager, a script) can tell it from a home
#: another gateway serves (:data:`HOME_SERVED_EXIT`) and from a start that failed (1).
HOME_NEWER_EXIT = 4

#: A rollback meant: set to the newest version that has served the home, it lets the one start it
#: is set for claim the home with an older version, and the claim lowers :data:`VERSION_FILE` to
#: that version. Read only at the claim, and only when it names exactly that newest version, so
#: one set for an earlier rollback allows no other. The claim takes it out of the process's
#: environment and its launch environment as it reads it, so no child and no restart carries it on.
ROLL_BACK_ENV = "PERSONALCLAW_ROLL_BACK_FROM"


class GatewayBaseUnresolved(RuntimeError):
    """This instance's gateway address could not be resolved.

    Raised instead of guessing a port. The message names every source that was
    consulted, because the operator action differs per source and a bare
    "could not resolve" would send them reading code.
    """


def _runtime_path() -> Path:
    from personalclaw.config.loader import config_dir

    return config_dir() / RUNTIME_FILE


def pid_is_alive(pid: int) -> bool:
    """Whether *pid* still exists. A record from a crashed gateway must not be trusted.

    PUBLIC because it is the project's one owner-liveness predicate, and a second copy is how two
    surfaces start disagreeing about whether a process is gone. `triggers.claims.orphaned_ids`
    (the boot pass) asks exactly this question about the process that granted a claim.

    A non-positive pid is "we cannot tell", and it answers False — NOT alive — because the two
    callers want opposite fallbacks and each states its own: the runtime record refuses to trust a
    pid-less row, and the claim pass never terminalizes on an unknown owner (it checks for an owner
    before asking this). Neither reads a bare False as "provably dead".
    """
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Exists but is owned by someone else — it exists, which is the question asked.
        return True
    except OSError:
        return False
    return True


def publish(port: int, *, pid: int | None = None) -> None:
    """Record *port* as the socket this gateway bound. Call once, right after bind.

    Writes BOTH projections: the process environment (inherited by children) and the
    per-home record (readable by a child whose environment was rebuilt). Both carry the
    same value from the same call, so they cannot drift.

    The record also says when the gateway process started (``process_facts``), so
    ``personalclaw stop`` can tell it from another program the system gives its pid once it
    has exited. A start that cannot be read is left out, and then ``stop`` signals nothing.

    A non-positive *port* is a hard error rather than a silent no-op. A gateway that
    cannot say which socket it bound cannot tell its children either, and the old
    ``if self._dashboard_port:`` guard turned that into a refusal deferred to the first
    tool call — i.e. exactly the silent misdirection this module exists to end.
    """
    if not isinstance(port, int) or isinstance(port, bool) or port <= 0:
        raise ValueError(
            f"gateway_base.publish() needs the bound port, got {port!r}. A gateway that "
            "cannot name its own socket cannot address its children."
        )
    from personalclaw import process_facts

    os.environ[PORT_ENV] = str(port)
    owner = int(pid if pid is not None else os.getpid())
    record = {"port": port, "pid": owner}
    found = process_facts.process(owner)
    if found is not None:
        record["started"] = found.started
    try:
        from personalclaw.atomic_write import atomic_json_write

        atomic_json_write(_runtime_path(), record)
    except OSError:
        # The environment projection already landed, which covers every child the gateway
        # spawns itself. Losing the file narrows the fallback; it does not misdirect.
        logger.warning(
            "could not write %s; children outside this process tree will "
            "have to resolve the port from the environment",
            RUNTIME_FILE,
            exc_info=True,
        )


def unpublish() -> None:
    """Drop the runtime record on shutdown. Never raises."""
    try:
        _runtime_path().unlink()
    except Exception:  # noqa: BLE001 - shutdown must not fail on a bookkeeping unlink
        logger.debug("could not remove %s", RUNTIME_FILE, exc_info=True)


class LiveGateway(NamedTuple):
    """A live gateway of this home, as its runtime record names it."""

    port: int
    pid: int
    #: When the gateway process started, in the kernel's own count (``process_facts``), or
    #: ``None`` when its record does not say.
    started: int | None = None


def live_gateway() -> LiveGateway | None:
    """The port and pid recorded by a LIVE gateway of this home, or ``None``.

    Deliberately does NOT consult the environment: this answers "is a gateway of this
    home up, and on what socket", and an operator's exported ``PERSONALCLAW_PORT`` is a
    hint about where to talk, not evidence that anything is listening.

    ``personalclaw stop`` reads the pid from here, because the record is the one account of
    this home's gateway that needs nothing installed: finding it by asking ``lsof`` who
    listens on a port failed on every host without ``lsof``, the published image included.
    A live pid is still only a pid, and a crash leaves the record behind for the system to
    hand that pid to another program, so a caller that signals it confirms first what runs
    under it (``process_facts.command_line``) and that it started when the record says
    (``started``).
    """
    try:
        raw = _runtime_path().read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        record = json.loads(raw)
        port = int(record["port"])
        pid = int(record.get("pid", 0))
        started = record.get("started")
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        logger.debug("ignoring malformed %s", RUNTIME_FILE)
        return None
    if port <= 0 or not pid_is_alive(pid):
        return None
    if not isinstance(started, int) or isinstance(started, bool):
        started = None
    return LiveGateway(port, pid, started)


def live_port() -> int | None:
    """The bound port recorded by a LIVE gateway of this home, or ``None`` (see
    :func:`live_gateway`)."""
    gateway = live_gateway()
    return gateway.port if gateway else None


class HomeAlreadyServed(RuntimeError):
    """Another process holds this home's claim, so no second gateway may start on it.

    ``str()`` is what the refused start prints: the gateway that serves the home, by its pid and
    address once it has shown it serves this home, else that it is still starting, and how to use
    or stop it instead. *pid* and *port* are ``0`` when they are not known.
    """

    def __init__(self, home: Path, pid: int = 0, port: int = 0) -> None:
        self.home = home
        self.pid = pid
        self.port = port
        which = (
            f"pid {pid}, http://127.0.0.1:{port}"
            if pid > 0 and port > 0
            else "it is still starting"
        )
        super().__init__(
            f"PersonalClaw did not start: another gateway already serves {home} ({which}). "
            f"Use that one, or stop it first: PERSONALCLAW_HOME={shlex.quote(str(home))} "
            "personalclaw stop"
        )


class HomeServedByNewer(RuntimeError):
    """A newer PersonalClaw than this one has served this home, so this one may not start on it.

    ``str()`` is what the refused start prints: both versions, why, and the two ways on: the newer
    version, or a rollback meant, after a snapshot.
    """

    def __init__(self, home: Path, running: str, newest: str) -> None:
        self.home = home
        self.running = running
        self.newest = newest
        super().__init__(
            f"PersonalClaw {running} did not start: this home was last used by PersonalClaw "
            f"{newest}, and an older version could lose what the newer one saved. Update to "
            f"{newest} or newer here. To roll back on purpose, take a snapshot first "
            f"(`personalclaw snapshot`), then start once with `{ROLL_BACK_ENV}={newest}`."
        )


class HomeNotClaimed(RuntimeError):
    """This home's claim could not be taken for a reason other than another process holding it.

    Fails closed: the lock is the only thing that keeps a second gateway off the home, so a home
    whose lock cannot be taken is not served. ``str()`` names the lock and why.
    """


@dataclass(frozen=True)
class HomeClaim:
    """This process's claim on *home*, the lock at *lock*, held from :func:`claim_home` until the
    process ends."""

    home: Path
    lock: Path
    #: The version this start rolled the home back from (:data:`ROLL_BACK_ENV`), else ``""``.
    rolled_back_from: str = ""


#: The claims this process holds, by home, each with the open lock file that IS the claim. Never
#: closed: the operating system lets go of a lock when its process ends, however it ends.
_held: dict[Path, tuple[HomeClaim, io.FileIO]] = {}


def claim_home(
    *, pair_sign_ins: Callable[[Path], None] | None = None, from_a_fixture: bool = False
) -> HomeClaim:
    """Claim this home for the gateway this process runs, or raise.

    The claim is an exclusive, non-blocking ``flock`` on ``<home>/gateway.lock``, opened through
    ``durability.home_paths.open_lock`` (the one way a lock in the home is opened: made ``0600``
    and empty, never through a link). Its descriptor stays open in this module until the process
    ends and is never handed to a child (``O_CLOEXEC``). So the operating system lets go of the
    claim on any exit, a crash included, no child the gateway started keeps it, and a restart's new
    image (``restart_request.start``, an ``os.execve``) loses it at the exec and claims again as it
    starts. Asked again for a home this process holds, it returns that claim.

    With the lock held it holds the home to the newest version that has served it
    (:func:`_hold_the_version`), and lets the lock go again when that refuses this version. A
    start that seeds the home from a fixture next says so (*from_a_fixture*): the home is decided
    an existing install (``install_origin.decide``). A *pair_sign_ins* runs there too, at every
    claim, with the lock held and before the stamp is raised: the session rows, not the stamp, say
    whether there is anything for it to end (``dashboard.sign_in_update``). It raises
    :class:`HomeNotClaimed` to stop the start.

    Raises :class:`HomeAlreadyServed` when another process holds the claim, naming the gateway that
    serves the home (:func:`_serving`), :class:`HomeServedByNewer` when a newer version has served
    it, and :class:`HomeNotClaimed` when the home cannot be made, its lock cannot be opened or taken
    for any other reason, or the version it keeps cannot be read or written.
    """
    from personalclaw.config.loader import config_dir
    from personalclaw.durability.home_paths import LinkInTheWay, open_lock

    try:
        home = config_dir()
    except OSError as exc:
        raise HomeNotClaimed(
            f"PersonalClaw did not start: its home cannot be made ({exc})."
        ) from exc
    held = _held.get(home)
    if held is not None:
        return held[0]
    lock = home / LOCK_FILE
    try:
        handle = open_lock(lock)
    except (LinkInTheWay, OSError) as exc:
        raise HomeNotClaimed(_not_claimed(home, lock, exc)) from exc
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        pid, port = _serving()
        raise HomeAlreadyServed(home, pid, port) from None
    except OSError as exc:
        handle.close()
        raise HomeNotClaimed(_not_claimed(home, lock, exc)) from exc
    try:
        rolled_back_from = _hold_the_version(home, pair_sign_ins, from_a_fixture=from_a_fixture)
    except BaseException:
        handle.close()
        raise
    claim = HomeClaim(home=home, lock=lock, rolled_back_from=rolled_back_from)
    _held[home] = (claim, handle)
    return claim


def _hold_the_version(
    home: Path,
    pair_sign_ins: Callable[[Path], None] | None = None,
    *,
    from_a_fixture: bool = False,
) -> str:
    """Hold *home*, whose lock this process holds, to the newest version that has served it: the
    version that served it last when that is newer than this one, else this one.

    No stamp yet (a new home, or one only versions before the stamp served) and an older stamp are
    raised to this version, an equal one is left as it is, and a newer one refuses this start
    (:class:`HomeServedByNewer`), unless :data:`ROLL_BACK_ENV` names exactly that newer version:
    then the stamp is lowered to this one, with the version it came down from, which is returned
    (``""`` otherwise). The variable is taken out of the environment whatever it says
    (:func:`personalclaw.env.forget_launch_variable`). A stamp that cannot be read or written, a
    link in its place included, and a version of this install that cannot be read fail closed
    (:class:`HomeNotClaimed`), as a lock that cannot be taken does.

    Before any stamp is written, whether the home is a new install is decided
    (``install_origin.decide``) and *pair_sign_ins* runs. Nothing runs for a start this refuses.
    """
    import time

    from personalclaw import __version__, versions
    from personalclaw.durability.home_paths import LinkInTheWay, home_path
    from personalclaw.env import forget_launch_variable

    meant = forget_launch_variable(ROLL_BACK_ENV)
    running = versions.parse_version(__version__)
    if running is None:
        raise HomeNotClaimed(
            f"PersonalClaw did not start: its own version ({__version__!r}) cannot be read, so it "
            f"cannot tell whether a newer PersonalClaw has served {home}."
        )
    try:
        path = home_path(home, VERSION_FILE)
        newest = _stamped(path)
    except (LinkInTheWay, OSError, ValueError) as exc:
        raise HomeNotClaimed(_unread_version(home, exc)) from exc
    stamped = versions.parse_version(newest) if newest else None
    rolling_back = stamped is not None and stamped > running
    if rolling_back and not versions.same_version(meant, newest):
        raise HomeServedByNewer(home, __version__, newest)
    # Whether this home is a new install, decided by its first start before anything of this start
    # is written into it, the version stamp included (`install_origin`).
    from personalclaw.durability import install_origin

    install_origin.decide(home, from_a_fixture=from_a_fixture)
    if pair_sign_ins is not None:
        pair_sign_ins(home)
    now = int(time.time())
    if rolling_back:
        _stamp(
            home,
            path,
            {
                "newest": __version__,
                "at": now,
                "rolled_back_from": newest,
                **install_origin.stamp_note(home),
            },
        )
        return newest
    if stamped is None or running > stamped:
        _stamp(home, path, {"newest": __version__, "at": now, **install_origin.stamp_note(home)})
    return ""


def _stamped(path: Path) -> str:
    """The newest version *path* says has served its home, ``""`` when there is no stamp yet.
    ``ValueError`` when it holds anything else: no JSON object, or no version it can order."""
    from personalclaw import versions

    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    try:
        record = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"it is not JSON ({exc.msg})") from exc
    newest = record.get("newest") if isinstance(record, dict) else None
    if not isinstance(newest, str) or versions.parse_version(newest) is None:
        raise ValueError("it names no version")
    return newest


def _stamp(home: Path, path: Path, record: dict[str, object]) -> None:
    """Write *record* at *path*, the version stamp, whole and private (``atomic_write``: 0600, in
    one rename, flushed to disk), or fail closed."""
    from personalclaw.atomic_write import atomic_write

    try:
        atomic_write(path, json.dumps(record, indent=2) + "\n", fsync=True)
    except OSError as exc:
        raise HomeNotClaimed(_unread_version(home, exc)) from exc


def _unread_version(home: Path, exc: BaseException) -> str:
    """What a start says when the version stamp of *home* cannot be read or written, *exc* being
    why."""
    from personalclaw.durability.home_paths import LinkInTheWay

    if isinstance(exc, LinkInTheWay):
        why = exc.why
    elif isinstance(exc, OSError) and exc.strerror:
        why = exc.strerror
    else:
        why = str(exc)
    path = home / VERSION_FILE
    return (
        f"PersonalClaw did not start: {path} could not be used ({why}). It says which PersonalClaw "
        f"last used this home, so the home is not served without it. If no newer PersonalClaw has "
        f"used this home, move {path} aside and start again."
    )


def _not_claimed(home: Path, lock: Path, exc: BaseException) -> str:
    """What a start says when *lock* cannot be opened or taken, *exc* being why."""
    from personalclaw.durability.home_paths import LinkInTheWay

    if isinstance(exc, LinkInTheWay):
        why = exc.why
    elif isinstance(exc, OSError) and exc.strerror:
        why = exc.strerror
    else:
        why = str(exc)
    return (
        f"PersonalClaw did not start: {lock} could not be locked ({why}). That lock is what keeps "
        f"a second gateway off {home}, so the home is not served without it."
    )


def rollback_into(version: str) -> str:
    """The newest PersonalClaw that has served this home when *version* is older than it, else
    ``""``: what a restart into *version*, which the owner asked for (an update to a pin older than
    the release running), names in :data:`ROLL_BACK_ENV` (``restart_request.request_restart``), and
    what ``personalclaw update`` tells the owner to name. A stamp that cannot be read answers
    ``""``: the new image's claim then says why it cannot start."""
    from personalclaw import versions
    from personalclaw.config.loader import config_dir
    from personalclaw.durability.home_paths import LinkInTheWay, home_path

    target = versions.parse_version(version)
    if target is None:
        return ""
    try:
        newest = _stamped(home_path(config_dir(), VERSION_FILE))
    except (LinkInTheWay, OSError, ValueError):
        return ""
    stamped = versions.parse_version(newest) if newest else None
    return newest if stamped is not None and target < stamped else ""


def roll_back_for_a_service(meant: str) -> str:
    """Lower this home's stamp to this install's version, for a restart a service manager starts:
    launchd and systemd start the gateway with an environment of their own, which carries no
    :data:`ROLL_BACK_ENV`, so ``personalclaw restart`` applies it before the restart, as the claim
    would. Returns the version the home came down from, ``""`` when the stamp is not newer than
    this install (nothing to roll back). Raises :class:`HomeServedByNewer` when *meant* names
    another version than the stamp's, and :class:`HomeNotClaimed` when the stamp cannot be read
    or written, or this install's version cannot be read."""
    import time

    from personalclaw import __version__, versions
    from personalclaw.config.loader import config_dir
    from personalclaw.durability import install_origin
    from personalclaw.durability.home_paths import LinkInTheWay, home_path

    home = config_dir()
    running = versions.parse_version(__version__)
    if running is None:
        raise HomeNotClaimed(
            f"PersonalClaw's own version ({__version__!r}) cannot be read, so it cannot roll "
            f"{home} back."
        )
    try:
        path = home_path(home, VERSION_FILE)
        newest = _stamped(path)
    except (LinkInTheWay, OSError, ValueError) as exc:
        raise HomeNotClaimed(_unread_version(home, exc)) from exc
    stamped = versions.parse_version(newest) if newest else None
    if stamped is None or not stamped > running:
        return ""
    if not versions.same_version(meant, newest):
        raise HomeServedByNewer(home, __version__, newest)
    _stamp(
        home,
        path,
        {
            "newest": __version__,
            "at": int(time.time()),
            "rolled_back_from": newest,
            **install_origin.stamp_note(home),
        },
    )
    return newest


def _serving() -> tuple[int, int]:
    """The pid and port of the gateway that holds this home's claim, once it has shown it serves
    this home: the port its runtime record names, where the gateway answering is asked whose it is
    (``home_gateway.reach``), which carries no credential. ``(0, 0)`` while the gateway has not
    recorded where it listens, or when what answers there is not this home's gateway."""
    recorded = live_gateway()
    if recorded is None:
        return 0, 0
    from personalclaw import home_gateway  # here, not above: home_gateway imports this module

    try:
        gateway = home_gateway.reach(recorded.port)
    except home_gateway.GatewayError:
        return 0, 0
    return gateway.pid or recorded.pid, gateway.port


def _configured_port() -> int | None:
    """The EXPLICIT port in ``dashboard.url``, or ``None``.

    Not ``parse_dashboard_url``: that substitutes ``_DEFAULT_PORT`` for a URL without a
    port, which is the guess being removed. A URL that names no port declares no port.
    """
    try:
        from personalclaw.config.loader import AppConfig

        url = str(AppConfig.load().dashboard.url or "").strip()
    except Exception:  # noqa: BLE001 - an unreadable config declares nothing
        logger.debug("dashboard.url unreadable", exc_info=True)
        return None
    if not url:
        return None
    if "://" not in url:
        url = f"http://{url}"
    try:
        port = urlparse(url).port
    except ValueError:
        logger.warning("dashboard.url %r has a malformed port; it declares nothing", url)
        return None
    return port if port and port > 0 else None


def resolve_port() -> int:
    """The port of THIS instance's gateway. Raises :class:`GatewayBaseUnresolved`.

    Never returns a default. See the module docstring for the order and the reasons.
    """
    raw_env = os.environ.get(PORT_ENV, "").strip()
    if raw_env:
        try:
            port = int(raw_env)
        except ValueError:
            port = 0
        if port > 0:
            return port
        logger.warning("%s=%r is not a usable port; ignoring it", PORT_ENV, raw_env)

    recorded = live_port()
    if recorded:
        return recorded

    configured = _configured_port()
    if configured:
        return configured

    raise GatewayBaseUnresolved(
        "cannot resolve this instance's gateway address: "
        f"{PORT_ENV} is unset, no live gateway record at "
        f"{_runtime_path()}, and dashboard.url declares no port. "
        "Refusing to assume the default port — on a multi-instance host that would "
        "send this request to a DIFFERENT instance's gateway (issue #2539). "
        f"Fix: start the gateway (it publishes its bound port), or set {PORT_ENV}, "
        "or give dashboard.url an explicit port."
    )


def resolve_api_base() -> str:
    """The gateway API base a child of this instance must call: ``127.0.0.1`` at the port
    :func:`resolve_port` names, once the gateway there has shown it serves this home
    (``home_gateway.child_base``).

    Raises :class:`GatewayBaseUnresolved` when no port names this instance's gateway, and
    ``home_gateway.GatewayError`` when the gateway at that port is not this home's, rather than
    returning a base that may point at a stranger.
    """
    from personalclaw import home_gateway  # here, not above: home_gateway imports this module

    return home_gateway.child_base(resolve_port())
