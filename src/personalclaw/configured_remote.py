"""The host a pull or fetch from the repository's own configured remote downloads from (F1b).

``git pull`` and ``git fetch`` name no host: they reach the remote the repository's configuration
points at. A reading of the command's text alone cannot say where that is, so the call asks, as
every reach to a host its command doesn't name does. Under YOLO in the owner's own watched chat
(``approval_grants.yolo_fetch_hosts``), this module answers where: the URL ``git remote get-url``
reads for that remote, run read-only in the folder the command runs in.

That destination is the one the owner configured. The agent cannot retarget it: ``git remote
set-url`` and ``git config`` write ``.git/config``, which is owner-only and refused
(``owner_only``). So the host is the owner's, not the command's.

Only one shape is read, and anything else answers ``None`` (the call asks, as before):

* the whole command is ``git pull`` or ``git fetch``: no other command, no operator, no
  redirection, no expansion, no variable set in front of it;
* no option of git's own (``-c``, ``--config-env``, ``-C``, ``--git-dir``…) and only the options
  that change nothing of where it reaches or what it sends (``command_effects``' fetch options):
  never ``--upload-pack``, ``-u``, ``--config``, a server option or submodules;
* at most a remote's name and plain branch names after it; a remote the command spells as an
  address (a URL, ``user@host:path``, a path) is the command's own, read as such elsewhere;
* the remote's URL is ``https://``, ``ssh://``, ``git://`` or ``user@host:path`` with a readable
  host. ``ext::``, ``file://``, a path and every other form answer ``None``.
"""

from __future__ import annotations

import re
import shlex
import subprocess
from urllib.parse import urlsplit

from personalclaw.command_effects import GIT_FETCH_OPTIONS

#: The subcommands this reads.
SUBCOMMANDS = frozenset({"pull", "fetch"})
#: The URL schemes a configured remote may use.
SCHEMES = frozenset({"https", "ssh", "git"})
#: A remote's name, as ``git remote add`` takes one and no address could be.
_REMOTE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
#: A plain branch name after the remote, which reaches nowhere else.
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,199}")
#: The fetch options that take the next word.
_VALUED = frozenset({"--depth", "--branch", "-b", "--filter"})
#: Characters that make a command more than one plain ``git`` invocation.
_SHELL = re.compile(r"[;&|<>`$(){}\[\]*?!~#\\\n\r'\"]")
#: How long one read of the repository's configuration may take.
TIMEOUT_S = 3.0


def remote_of(command: str) -> tuple[str, str | None] | None:
    """``(subcommand, remote)`` when *command* is exactly a pull or fetch in the one shape this
    reads (the remote ``None`` when it names none), else ``None``."""
    if not command or _SHELL.search(command):
        return None
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        return None
    if len(words) < 2 or words[0] != "git" or words[1] not in SUBCOMMANDS:
        return None
    operands: list[str] = []
    i = 2
    while i < len(words):
        word = words[i]
        name, given, _value = word.partition("=")
        if word.startswith("-"):
            if name not in GIT_FETCH_OPTIONS:
                return None
            if name in _VALUED and not given:
                i += 1
                if i >= len(words) or words[i].startswith("-"):
                    return None
        else:
            operands.append(word)
        i += 1
    if not operands:
        return words[1], None
    remote, *refs = operands
    if not _REMOTE.fullmatch(remote) or not all(_REF.fullmatch(r) for r in refs):
        return None
    return words[1], remote


def host_of(url: str) -> str | None:
    """The host a configured remote's *url* reaches, for the forms :data:`SCHEMES` names and
    ``user@host:path``; ``None`` for anything else."""
    url = url.strip()
    if "::" in url:
        return None  # a remote helper (`ext::…`, `hg::…`): it decides where it goes
    if "://" in url:
        parts = urlsplit(url)
        if parts.scheme.lower() not in SCHEMES or not parts.hostname:
            return None
        return parts.hostname.lower()
    match = re.fullmatch(r"(?:[A-Za-z0-9._-]+@)?([A-Za-z0-9.-]+):(?!/)[^\s]+", url)
    return match.group(1).lower() if match else None


def _git(cwd: str, *args: str) -> str | None:
    """One read-only ``git`` answer in *cwd*, or ``None``. It runs as every git PersonalClaw runs
    in a repository an agent can write (``net.git``: ``git_argv``'s settings, so the repository's
    own configuration runs no program, and ``git_env``'s allowlist, which keeps the files git reads
    its configuration from), so the URL it reads is the one git itself would use, every
    ``insteadOf`` applied. It never prompts."""
    from personalclaw.net import git as net_git

    git_argv, git_env = net_git.git_argv, net_git.git_env  # by the names its audits read
    try:
        done = subprocess.run(  # noqa: S603 - a fixed git read, through net.git
            git_argv(["-C", cwd, *args]),
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            env=git_env(site="configured-remote-git"),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _default_remote(cwd: str) -> str | None:
    """The remote a ``git pull`` or ``git fetch`` that names none reaches: the current branch's
    configured remote, else ``origin``."""
    branch = _git(cwd, "symbolic-ref", "--quiet", "--short", "HEAD")
    if branch and _REF.fullmatch(branch):
        configured = _git(cwd, "config", "--get", f"branch.{branch}.remote")
        if configured and configured != ".":
            return configured if _REMOTE.fullmatch(configured) else None
    return "origin"


def screened_form(url: str) -> str:
    """*url* as the long-query and credential screens read it: as read, except that an ``ssh://``
    address's login name (``ssh://git@host/…``) is left out. It is a name, never a secret, since
    ssh signs in with keys; a password beside it (``user:…@``) stays, and so does any user of an
    ``https://`` address, where a token is often written as one."""
    parts = urlsplit(url)
    if parts.scheme.lower() != "ssh" or not parts.username or parts.password is not None:
        return url
    return parts._replace(netloc=parts.netloc.rpartition("@")[2]).geturl()


def fetch_remote(command: str, cwd: str) -> tuple[str, str] | None:
    """``(host, url)`` of the remote *command*, a pull or fetch from the repository's own
    configured remote, run in *cwd*, downloads from; ``None`` for every other command, remote or
    URL. The URL is handed back as read, so the screens a command's own URL meets (a long query,
    a key or token) are run over it as well."""
    read = remote_of(command)
    if read is None or not cwd:
        return None
    _sub, remote = read
    remote = remote if remote is not None else _default_remote(cwd)
    if remote is None:
        return None
    url = _git(cwd, "remote", "get-url", remote)
    host = host_of(url) if url else None
    return (host, url) if host and url else None


def fetch_host(command: str, cwd: str) -> str | None:
    """The host of :func:`fetch_remote`, or ``None``."""
    found = fetch_remote(command, cwd)
    return found[0] if found else None
