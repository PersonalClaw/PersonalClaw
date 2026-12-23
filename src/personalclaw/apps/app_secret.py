"""Per-app proxy secret — mint + read the HMAC key that authenticates the proxy.

An app backend binds on loopback with no inbound auth of its own (see "Inbound
authentication" in ``docs/architecture/app-platform.md``): the port is a *network* boundary, not
an *authorization* one. To make the permission model hold, every request the gateway
reverse-proxy forwards is signed with an HMAC over a per-app secret, and the backend's
SDK middleware refuses anything unsigned (fail-closed). This module owns that secret so the
call sites agree:

- :func:`mint_app_secret` — used by the backend supervisor each time it launches the backend,
  to mint a fresh secret, which it writes to the backend's standard input once and keeps on the
  running backend (``RunningBackend.secret``). It first removes the file an older version kept
  the secret in, as far as it can.
- :func:`read_app_secret` — used by the signers at forward time: the running backend's
  secret, or ``None`` when none runs (the signer then fails closed rather than forwarding
  unsigned).

The secret is a 256-bit hex token (``secrets.token_hex(32)``), held in the gateway's memory
only. It is in no file and no environment, and its value is NEVER logged.

**It lasts as long as the backend it protects.** Each launch mints a new one: the backend that
starts is the only one holding it, and it is gone the next time the backend starts (a gateway
restart, an update, a crash revived).
"""

from __future__ import annotations

import logging
import secrets
import stat
from pathlib import Path

from personalclaw.apps.manager import app_dir, apps_dir

logger = logging.getLogger(__name__)

APP_SECRET_FILENAME = ".app_secret"
_SECRET_BYTES = 32  # 256-bit → 64 hex chars


def secret_path(name: str) -> Path:
    """``apps_dir()/<app>/.app_secret``: where an older version kept the secret. Nothing writes
    it now; :func:`mint_app_secret` and :func:`remove_old_secrets` remove what is there."""
    return app_dir(name) / APP_SECRET_FILENAME


def _kind(mode: int) -> str:
    """What an entry of *mode* is, in a word for a log line."""
    if stat.S_ISDIR(mode):
        return "folder"
    if stat.S_ISFIFO(mode):
        return "pipe"
    if stat.S_ISSOCK(mode):
        return "socket"
    if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
        return "device"
    return "special file"


def _remove_old(name: str, path: Path) -> bool:
    """Remove the file an older version kept app *name*'s secret in, at *path*: a regular file
    or a link (a link is removed, never followed). Anything else there (a folder, a pipe, a
    socket) is left in place, with one log line naming the app and what the entry is. ``False``
    when something is still there."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return True
    except OSError as exc:
        logger.warning("app %s: could not read %s: %s", name, path, exc.__class__.__name__)
        return False
    if not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
        logger.warning("app %s: left the %s at %s in place", name, _kind(mode), path)
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return True
    except OSError as exc:
        logger.warning("app %s: could not remove %s: %s", name, path, exc.__class__.__name__)
        return False
    return True


def remove_old_secrets() -> int:
    """Remove the secret file an older version left in every installed app's folder. Run once at
    gateway start, before any backend starts. Returns how many it left in place."""
    try:
        folders = [p for p in apps_dir().iterdir() if p.is_dir() and not p.is_symlink()]
    except OSError:
        return 0
    return sum(not _remove_old(folder.name, folder / APP_SECRET_FILENAME) for folder in folders)


def mint_app_secret(name: str) -> str:
    """Mint app ``name``'s proxy secret for the backend about to start.

    A new one on every call: the supervisor calls this only when it is about to launch a
    backend, when no live backend holds the old one (see the module docstring). The file an
    older version kept a secret in at :func:`secret_path` is removed first, as far as it can be
    (:func:`_remove_old`); nothing reads that file now, so what is left there does not stop the
    start. Never logs the secret value.
    """
    _remove_old(name, secret_path(name))
    return secrets.token_hex(_SECRET_BYTES)


def read_app_secret(name: str) -> str | None:
    """App ``name``'s proxy secret for signing: its running backend's. ``None`` when none runs.

    Used by the signers at forward time. Does NOT mint — the supervisor mints at each start; no
    running backend means none was started protected, so the signer fails closed. Never logs
    the secret value.
    """
    from personalclaw.apps import backend_runtime

    rb = backend_runtime.get_backend_supervisor().get(name)
    return (rb.secret or None) if rb is not None else None


def proxy_signature(name: str, method: str, path_qs: str, body: bytes) -> str | None:
    """The ``X-PersonalClaw-Proxy`` value for a request the gateway sends app ``name``'s backend,
    or ``None`` when the app has no secret (its backend was never started protected, and the
    request must not go unsigned).

    *path_qs* is the exact wire path and query the backend's aiohttp reads as
    ``request.raw_path``, and *body* the exact bytes sent (``b""`` for none): the signature covers
    both. The one signer for every such request — the dashboard's reverse proxy and an agent's
    or a trigger's ``call_app_route`` — so an app's fail-closed middleware
    (`sdk.security.require_proxy_signature`) admits them alike.
    """
    from personalclaw.proxy_signature import sign_proxy_request

    secret = read_app_secret(name)
    return sign_proxy_request(secret, method, path_qs, body) if secret else None
