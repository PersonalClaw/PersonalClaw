"""OS-level sandbox for agent child processes.

Hides sensitive credential paths from an agent child's subprocess tree, by the level a launch
asks for (:func:`wrap_argv`): ``standard``, which ``auto`` means, hides ``~/.gnupg``, ``~/.gpg``,
``~/.config/gcloud``, ``~/.azure`` and ``~/.docker``; ``strict`` also hides ``~/.aws``,
``~/.kube``, the single credential files and ``~/.ssh``, exposing ``~/.ssh/known_hosts`` while
hiding the other SSH files (keys, config, etc.). It uses platform-native isolation:

- **Linux**: fork → ``unshare(CLONE_NEWUSER)`` → parent writes identity
  UID/GID map → ``unshare(CLONE_NEWNS)`` → bind-mount empty dirs → exec.
  The child retains the real UID so all toolchains work normally.
- **macOS**: ``sandbox-exec`` with a Seatbelt profile that denies reads

Both also keep the home's owner-only paths (``owner_only``: what runs as the owner, and what
they allowed) unwritable at every level, and, for a command started for work that may change none
of your memory (an Incognito or Temporary chat's, an app's not given your memory, a turn someone
other than you asked for), the memory folders too (:func:`_memory_fence`), which a command started
for work that may read none of your memory (a Temporary chat's, an app's not given your memory)
cannot read either (:func:`_memory_hidden`). The macOS profile also keeps the owner's own git
settings and shell startup files in her home folder unwritable (:func:`_owners_own_fence`); on
Linux only the screen holds those, since holding them would make her whole home folder read-only.
Neither fences a repository's git settings and hook scripts, which ``owner_only`` lists too: git
writes those itself in a shell's ordinary work.

A command a run starts is also held to the run's egress tier here (:func:`wrap_argv`): when the
tier takes its network away, the Linux child gets a network namespace of its own with nothing in
it (``unshare(CLONE_NEWNET)``), and the Seatbelt profile denies the network, this machine's own
included.

The parent PersonalClaw process is completely unaffected — isolation applies
only to the spawned child.  Falls back gracefully to no sandbox when the
OS mechanism is unavailable (logged as warning), except for a command whose
run gives it no network, which is refused rather than run with the network.

Config: ``"sandbox": "auto" | "off"`` in ``~/.personalclaw/config.json``.
``"auto"`` (default) uses namespace sandbox on Linux, seatbelt on macOS.
"""

import functools
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from pathlib import Path

from personalclaw.env import gateway_env

logger = logging.getLogger(__name__)

# Sensitive directories to hide from the agent subprocess tree.
# "strict" mode hides all; "standard" mode only hides non-workflow dirs.
_STRICT_DIRS: list[str] = [
    ".aws",
    ".gnupg",
    ".gpg",
    ".config/gcloud",
    ".azure",
    ".docker",
    ".kube",
]

_STANDARD_DIRS: list[str] = [
    ".gnupg",
    ".gpg",
    ".config/gcloud",
    ".azure",
    ".docker",
]

# CC mode: hides all credential dirs including .aws, but selectively exposes
# .aws/config (some Anthropic-compatible providers reach AWS via
# credential_process). All other .aws files (credentials, sso cache, etc.)
# are filesystem-hidden via bind mount.
_CC_DIRS: list[str] = [
    ".aws",
    ".gnupg",
    ".gpg",
    ".config/gcloud",
    ".azure",
    ".docker",
    ".kube",
]

# CC mode: files to expose read-only inside otherwise-hidden dirs.
# After hiding the parent dir, these are recreated with original content.
_CC_EXPOSE_FILES: list[str] = [
    ".aws/config",
]

# CC mode: individual sensitive files that aren't inside the hidden dirs above.
# These require file-level (not directory-level) sandbox enforcement. The credential store's
# file joins them from wherever the home is (`_hidden_files`), not from `$HOME`.
_CC_FILES: list[str] = [
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".git-credentials",
]

# Sensitive env var prefixes to scrub from the child environment.
# Scrubbed in ALL modes (standard + strict) — credential_process reads
# from ~/.aws/config, not env vars, so scrubbing is always safe.
_SENSITIVE_ENV_PREFIXES: list[str] = [
    "AWS_SECRET",
    "AWS_SESSION",
    "SSH_AUTH_SOCK",
    "GNUPGHOME",
    "GIT_ASKPASS",
]

# Additional credential names scrubbed only in cc/strict modes (LLM-controlled
# agent subprocesses). Mirrors the file-level deny list for ~/.personalclaw/.env:
# `AppConfig.load_credentials` (config/loader.py) mirrors these into os.environ for the
# gateway and the children it starts with its own environment (such as an MCP server of the
# owner's own), but a sandboxed agent must not see them via env any more than via the
# bind-mounted file. Use exact-name matches by virtue of the prefix iteration's startswith check.
_AGENT_DENIED_ENV_KEYS: list[str] = [
    "SLACK_BOT_TOKEN",
    "SLACK_APP_TOKEN",
    "SLACK_USER_TOKEN",
    "PERSONALCLAW_OWNER_ID",
]


# ── Child environment allowlist ──

#: What an agent-influenced child process inherits, BY NAME — an allowlist, swept to the
#: hook/cron/bash spawn sites.
#:
#: 🔴 MEASURED, and the reason this is an allowlist rather than another name-pattern
#: denylist: a real gateway process carried **121** environment variables, essentially all
#: of them inherited from whatever the launching shell had grown to include (terminal,
#: tooling, agent-CLI and cloud-SDK variables). A denylist can only refuse the credential
#: shapes it already knows about; the set a child legitimately NEEDS is small and stable.
#: `AppConfig.load_credentials` (`config/loader.py`) also mirrors `.env` credentials into
#: `os.environ` deliberately, for the gateway and the children it starts with its own
#: environment — which is exactly the inheritance a hook or cron script must not get for free.
#:
#: Widening this set is a security decision. The seam for a script that needs one more
#: variable is `sandbox.env_passthrough` in `config.json` — an OPERATOR surface. It is
#: deliberately not reachable from a trigger payload or an action config: a payload-declared
#: name would be an exfiltration channel (`{"env_passthrough": ["ANTHROPIC_API_KEY"]}`).
CHILD_ENV_BASE_NAMES: frozenset[str] = frozenset(
    {
        # Resolution + shell basics. Without PATH nothing runs at all.
        "PATH",
        "SHELL",
        "PWD",
        "TERM",
        # The ceiling shim runs ``python -m personalclaw._spawn_exec_shim`` (see
        # ``spawn_shim_argv``): dropping PYTHONPATH breaks that import in any layout where
        # the package is not on the interpreter's default path, which is a total spawn
        # OUTAGE rather than a tightening. The gateway's own PYTHONPATH is trusted — a
        # trigger payload can never set it (``bash_provider.PROTECTED_ENV_NAMES``).
        "PYTHONPATH",
        # Where Python keeps bytecode caches. A Python child has to write them where the gateway
        # reads them: measured, a pip that installed an app package over another version wrote
        # the new cache beside the source, the gateway read the old one from its prefix (same
        # size, same second), and ran the old version's code. Protected from payloads the same.
        "PYTHONPYCACHEPREFIX",
        # Locale + time. A script that prints non-ASCII or formats a date reads these, and
        # the failure without them is a mojibake/UnicodeEncodeError far from the cause.
        "LANG",
        "LANGUAGE",
        "LC_ALL",
        "LC_COLLATE",
        "LC_CTYPE",
        "LC_MESSAGES",
        "LC_MONETARY",
        "LC_NUMERIC",
        "LC_TIME",
        "TZ",
        # Home-equivalents: where a child reads its config and writes its scratch files.
        "HOME",
        "TMPDIR",
        "TEMP",
        "TMP",
        "USER",
        "LOGNAME",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_RUNTIME_DIR",
        "XDG_STATE_HOME",
        # What the libraries a feature loads are told in the gateway (``library_env``): the Hugging
        # Face hub sends only a token it is handed and no file over its native transfer client,
        # onnxruntime starts no telemetry, and the code map's grammars are read from the home and
        # downloaded by nothing but PersonalClaw. A model engine or a voice a child runs loads the
        # same libraries, so it reads the same settings: it finds no token file outside the home,
        # writes nothing there, reports nothing and downloads nothing past the egress guard.
        "HF_HUB_DISABLE_IMPLICIT_TOKEN",
        "HF_HUB_DISABLE_XET",
        "HF_HUB_DISABLE_TELEMETRY",
        "ORT_DISABLE_TELEMETRY",
        "TREE_SITTER_LANGUAGE_PACK_CACHE_DIR",
        "TREE_SITTER_LANGUAGE_PACK_MANIFEST_URL",
        # How the network works HERE. Absent on the host this was measured on, but a
        # corporate install has them, and a script that curls or pip-installs without them
        # fails SILENTLY (a hang, then a timeout) — the worst diagnostic shape there is.
        # A proxy address can carry a login (`http://ada:pw@proxy:3128`); a child gets the
        # address without it (`_without_credentials`).
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        # git's own trust settings: behind a proxy that re-signs TLS, a clone verifies the server
        # only with them. Paths, not credentials. (`GIT_SSL_NO_VERIFY`, which turns verification
        # off, is deliberately not here.)
        "GIT_SSL_CAINFO",
        "GIT_SSL_CAPATH",
        # The three PersonalClaw vars: which home, which workspace, which instance. A child
        # that loses these addresses a DIFFERENT install (the default home, port 10000).
        "PERSONALCLAW_HOME",
        "PERSONALCLAW_WORKSPACE",
        "PERSONALCLAW_PORT",
    }
)

_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: A package installer's own settings, which the install it runs also gets (``build_child_env``'s
#: ``installer=``). pip reads ``PIP_<OPTION>`` and npm ``npm_config_<key>`` from the environment:
#: where the index or registry is, which certificate to trust, the cache, the timeouts. The rest of
#: their configuration is in files under ``HOME``, which the base already passes.
INSTALLER_ENV_PREFIXES: dict[str, tuple[str, ...]] = {
    "pip": ("PIP_",),
    "npm": ("npm_config_", "NPM_CONFIG_"),
}

#: Installer settings, by the part after the prefix (lower-cased), an install never takes from the
#: environment: where it lands is the caller's to say (pip's ``target``/``prefix``/``root``/``user``
#: and npm's ``global``/``location``/``prefix`` would move it). npm also keeps a registry login in
#: the keys that start with ``_`` (``_auth``, ``_authToken``, ``_password``), which
#: ``_installer_names`` leaves out with every other credential-named key.
_INSTALLER_LOCATION_KEYS: dict[str, frozenset[str]] = {
    "pip": frozenset({"target", "prefix", "root", "user"}),
    "npm": frozenset({"global", "location", "prefix"}),
}


def _installer_names(installer: str, src: dict[str, str]) -> set[str]:
    """The names in *src* that are *installer*'s own settings, less the ones it never gets."""
    if not installer:
        return set()
    from personalclaw.apps.secret_fields import is_credential_field_name

    prefixes = INSTALLER_ENV_PREFIXES[installer]
    location = _INSTALLER_LOCATION_KEYS[installer]
    out: set[str] = set()
    for name in src:
        prefix = next((p for p in prefixes if name.startswith(p)), None)
        if prefix is None or not _ENV_NAME_RE.match(name):
            continue
        key = name[len(prefix) :].lower()
        if key in location or key.startswith("_") or is_credential_field_name(key):
            continue
        out.add(name)
    return out


def _without_credentials(name: str, value: str) -> str:
    """*value* with the user name and password taken out of any address in it."""
    from personalclaw.security import strip_url_userinfo

    kept = strip_url_userinfo(value)
    if name.upper().endswith("PROXY") and "@" in kept and "://" not in kept:
        # A proxy may be written without a scheme (`ada:pw@proxy:3128`), which curl, urllib and
        # requests all read as an http:// address.
        kept = kept.rsplit("@", 1)[1]
    return kept


#: ``(site, name)`` pairs already warned about, so a hook firing every minute says it once.
_left_out_said: set[tuple[str, str]] = set()


def _say_left_out(site: str, name: str) -> None:
    if (site, name) in _left_out_said:
        return
    _left_out_said.add((site, name))
    logger.warning(
        "%s child env: %s is passed without the user name and password in its value. A child "
        "that needs them must be granted %s BY NAME in sandbox.env_passthrough (config.json).",
        site,
        name,
        name,
    )


def env_name_is_sensitive(name: str) -> bool:
    """Whether *name* is credential-shaped by the floor (``_SENSITIVE_ENV_PREFIXES``).

    The floor applies to EVERYTHING that lands in a child environment — the inherited
    base, an operator's declared passthrough, and the values a call site injects. A floor a
    declaration could lower would not be a floor.
    """
    return any(name.startswith(prefix) for prefix in _SENSITIVE_ENV_PREFIXES)


def _declared_env_passthrough(site: str) -> set[str]:
    """The operator-declared extra variable names, floor-filtered and name-validated.

    Fail-open to "nothing declared" if the config cannot be read, matching
    ``ResourceCeilings.from_config``: a broken config must never block a spawn. Failing
    open here is safe in the security direction — it yields the NARROWER environment.
    """
    try:
        from personalclaw.config.loader import AppConfig

        declared = list(AppConfig.load().sandbox.env_passthrough)
    except Exception:
        logger.debug("sandbox.env_passthrough unreadable; passing only the base", exc_info=True)
        return set()

    out: set[str] = set()
    for raw in declared:
        name = str(raw).strip()
        if not _ENV_NAME_RE.match(name):
            logger.warning(
                "sandbox.env_passthrough entry %r is not a valid environment variable "
                "name; ignoring it (%s children)",
                raw,
                site,
            )
            continue
        if env_name_is_sensitive(name):
            logger.warning(
                "sandbox.env_passthrough names %s, which the credential floor refuses; "
                "it is NOT passed to %s children",
                name,
                site,
            )
            continue
        out.add(name)
    return out


def app_env_name_refusal(name: str) -> str:
    """Why an app may not declare *name* as a variable its child reads from the gateway's
    environment, or ``""`` when it may.

    An app declares names its CLI or backend uses to pick a provider, a region or a model
    (:func:`declared_env`). Stricter than ``sandbox.env_passthrough``, whose names the owner
    chose: an app's declaration is not the owner's decision, so it never carries a credential —
    neither a name the floor refuses nor one shaped like a credential
    (``workflows.workspace.looks_secret``: a key, a token, a password, a credentials file). A
    child reads its keys from its own config or credential files.
    """
    from personalclaw.workflows.workspace import looks_secret

    if not _ENV_NAME_RE.match(name):
        return "not a valid environment variable name"
    if env_name_is_sensitive(name) or looks_secret(name):
        return "credential-shaped, and an app never passes a credential through"
    return ""


def declared_env(
    names: Iterable[str], *, site: str, source: dict[str, str] | None = None
) -> dict[str, str]:
    """The variables an app declared its child reads, as the gateway's environment holds them.

    For each name :func:`app_env_name_refusal` allows that is set in *source* (the gateway's
    environment by default): its value, without the user name and password of any address in
    it, as the inherited base is passed. A child built by :func:`build_child_env` takes these as
    part of its *extra*, so the credential floor holds for them a second time there.
    """
    src = gateway_env() if source is None else dict(source)
    out: dict[str, str] = {}
    for raw in names or ():
        name = str(raw).strip()
        if app_env_name_refusal(name) or name not in src:
            continue
        kept = _without_credentials(name, src[name])
        if kept != src[name]:
            _say_left_out(site, name)
        out[name] = kept
    return out


def build_child_env(
    *,
    site: str,
    extra: "dict[str, str] | None" = None,
    source: "dict[str, str] | None" = None,
    installer: str = "",
    ssh_agent: bool = False,
) -> dict[str, str]:
    """The environment a child process runs with when it runs code PersonalClaw did not write:
    an agent's command, a hook or cron script, an app's installs, hooks, backend, worker, engine
    and MCP servers.

    Built from :data:`CHILD_ENV_BASE_NAMES` plus the operator's declared
    ``sandbox.env_passthrough`` names, never from a copy of the parent environment, then
    layered with *extra* — the values the CALL SITE computes (a hook's event/context, a
    trigger's ``$variables``) rather than inherits. *installer* (``"pip"`` or ``"npm"``) adds
    that installer's own settings, for a child that installs packages
    (:data:`INSTALLER_ENV_PREFIXES`).

    An inherited value with a login in it (a proxy address, an index URL) is passed without it:
    ``http://ada:pw@proxy:3128`` reaches the child as ``http://proxy:3128``. A name the operator
    declared is passed as it is, because declaring it is the decision to hand it over.

    *site* names the spawn site in the logs. Withheld variable names are logged (names
    only, never values) so a script that breaks for want of one is diagnosable instead of a
    silent mystery — a dropped variable is otherwise indistinguishable from a bug in the
    script.

    *ssh_agent* passes the owner's SSH agent socket (``SSH_AUTH_SOCK``) and nothing else, for a
    child that signs in over ssh with the owner's keys: git or rsync to a remote. It is the one
    way past the credential floor, which refuses that name from *extra* and from a declaration,
    so no other child reaches the agent.
    """
    src = gateway_env() if source is None else dict(source)
    declared = _declared_env_passthrough(site)
    names = CHILD_ENV_BASE_NAMES | declared | _installer_names(installer, src)
    env: dict[str, str] = {}
    for name in sorted(names):
        # The floor is enforced HERE, at the one point where a name becomes a variable in a
        # child environment — not only where declarations are parsed. The parse-time check
        # exists to WARN the operator which entry was ignored and why; this one is what makes
        # the floor hold no matter how a name reached `names`.
        if name not in src or env_name_is_sensitive(name):
            continue
        value = src[name]
        if name not in declared:
            kept = _without_credentials(name, value)
            if kept != value:
                _say_left_out(site, name)
            value = kept
        env[name] = value

    withheld = sorted(name for name in src if name not in env)
    if withheld:
        logger.debug(
            "%s child env: kept %d of %d variables. Withheld: %s. A script that needs one "
            "of these must be granted it BY NAME in sandbox.env_passthrough (config.json).",
            site,
            len(env),
            len(src),
            ", ".join(withheld),
        )

    for name, value in (extra or {}).items():
        if env_name_is_sensitive(name):
            logger.warning(
                "%s: refusing to set credential-shaped variable %s in the child " "environment",
                site,
                name,
            )
            continue
        env[name] = str(value)
    if ssh_agent and src.get("SSH_AUTH_SOCK"):
        env["SSH_AUTH_SOCK"] = src["SSH_AUTH_SOCK"]
    return env


def exact_env_argv(env: "dict[str, str]") -> "list[str] | None":
    """An argv prefix that starts a command with exactly *env*, whatever environment the process
    that starts it holds, or ``None`` when the system's ``env`` is not there.

    For a command PersonalClaw hands to another program to start: a durable workflow step runs in
    a tmux session, and a session starts from the environment its tmux SERVER was started with,
    by whichever client that was. ``env -i`` empties it and sets *env* (a :func:`build_child_env`
    result). ``env`` is resolved on the system utility path, never ``$PATH``.
    """
    env_bin = _resolve_enforcement_bin("env")
    if env_bin is None:
        return None
    return [env_bin, "-i", *(f"{name}={value}" for name, value in sorted(env.items()))]


def credentials_left_out(*, installer: str = "") -> list[str]:
    """The inherited variables :func:`build_child_env` passes without the login in their value."""
    src = gateway_env()
    declared = _declared_env_passthrough("install")
    names = (CHILD_ENV_BASE_NAMES | _installer_names(installer, src)) - declared
    return sorted(
        name
        for name in names
        if name in src
        and not env_name_is_sensitive(name)
        and _without_credentials(name, src[name]) != src[name]
    )


#: How pip and npm say a proxy or an index wanted a login it was not given.
_LOGIN_REFUSED_RE = re.compile(
    r"Tunnel connection failed: 407|407 Proxy Authentication Required|HTTP error 40[13]\b|"
    r"40[13] Client Error|\bE40[137]\b"
)


def login_left_out_note(output: str, *, installer: str) -> str:
    """What an install failure says when a proxy or index asked for the login PersonalClaw kept
    out of the install's environment, or ``""``.

    Only when *output* shows that refusal AND an inherited value really lost a login: otherwise
    the failure has another cause, and naming a proxy password would send the reader after it.
    """
    if not _LOGIN_REFUSED_RE.search(output):
        return ""
    names = credentials_left_out(installer=installer)
    if not names:
        return ""
    if len(names) == 1:
        (name,) = names
        return (
            f"The proxy or package index asked for a login, and PersonalClaw gives an install "
            f"{name} without the user name and password in it. To pass it as it is, add {name} "
            "under Settings → Security → Child environment passthrough: every process "
            "PersonalClaw starts then gets it with the password."
        )
    listed = ", ".join(names[:-1]) + f" and {names[-1]}"
    return (
        f"The proxy or package index asked for a login, and PersonalClaw gives an install "
        f"{listed} without the user names and passwords in them. To pass them as they are, add "
        "their names under Settings → Security → Child environment passthrough: every process "
        "PersonalClaw starts then gets them with the passwords."
    )


# ── Availability probes ──
#
# Both probes answer a HOST FACT — "can this kernel/OS give me this mechanism" — and both
# answer it by SPAWNING (a fork for the namespace probe, a `sandbox-exec -f <profile>
# /usr/bin/true` subprocess plus an mkstemp/unlink for the seatbelt one). The repo's own
# un-ceilinged-spawn audit already classes them that way ("host-fact: sandbox-exec
# availability probe", alongside the ssh/docker/lima daemon probes).
#
# So they are memoised per process, exactly like `_ssh_supports_accept_new` below. This is
# NOT redundant with `detect_backend`'s cache: that cache is keyed on the sandbox MODE, and
# the mode is the isolation LEVEL ("auto"/"standard"/"cc"/"strict"), not a host property.
# The five `wrap_argv` call sites pass four different mode strings — `bash_provider` "auto",
# `schedule_script` "standard", `pack_parse` "strict", `builtin_tools`/`sandbox_providers.none`
# whatever the caller carries — so consecutive spawns from different subsystems flipped the
# key and re-derived the backend every time. Measured on a macOS < 26 host: six `wrap_argv`
# calls over that alternating mode sequence spawned SIX `sandbox-exec` probes, i.e. one per
# call, so a cron script interleaved with agent turns paid a probe subprocess on every run.
# Memoising the host fact makes it one per process while leaving `detect_backend`'s
# mode-keyed derivation (which "off" depends on) exactly as it was.
#
# `reset_backend()` clears these too, so a test or a config change can still re-measure.


#: The child module that answers whether this host lets a new process take namespaces.
_NAMESPACE_PROBE = "personalclaw._namespace_probe"

#: How long a namespace probe's child may take to answer. It starts in about 0.1 s (a median of
#: 90 ms one at a time and at most 180 ms sixteen at once, on a host at load 8, 2026-10-28), and an
#: unanswered probe costs the command that asked a refusal, so the bound is far past any start.
_NAMESPACE_PROBE_TIMEOUT = 30.0


def _namespaces_take(*names: str) -> bool | None:
    """Whether a new process can take the namespaces *names* (``_namespace_probe.NAMESPACES``),
    with one ``unshare`` call each, in the order given: ``True``, ``False`` when the host refused
    a call, or ``None`` when that is not known.

    Asked of a child started fresh (``subprocess`` with no ``preexec_fn``, so nothing of this
    process's runs in it before it execs), never of a fork of this one: the gateway and a test
    worker have other threads, and a forked copy that ran Python inherited every lock one of them
    held at the fork, with no thread left to release it. A copy that waited on one never exited,
    and the probe waited on it with no bound (#5638).

    Only the child's own refusal (``_namespace_probe.REFUSED``) is a no. A child that does not
    answer within :data:`_NAMESPACE_PROBE_TIMEOUT`, cannot be started, is killed, or exits any
    other way is unknown, and an unknown is never read as no: that would turn the sandbox off.

    The child is handed the home this process is in (``PERSONALCLAW_HOME``, resolved and not
    made), as the upload scan's child is. It reads nothing there, but a PersonalClaw interpreter
    left to find its own home finds the default one, which need not be this process's: a test's
    home is chosen in the process, not in its environment, and the tests' real-home guard refuses
    a child that would find the owner's (#5744).
    """
    from personalclaw._namespace_probe import REFUSED, TAKEN
    from personalclaw.config.loader import resolve_config_dir
    from personalclaw.self_update import python_child_argv

    try:
        done = subprocess.run(
            python_child_argv(_NAMESPACE_PROBE, *names),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=dict(os.environ, PERSONALCLAW_HOME=str(resolve_config_dir())),
            timeout=_NAMESPACE_PROBE_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("The sandbox's namespace check did not answer: %s", exc)
        return None
    if done.returncode == TAKEN:
        return True
    if done.returncode == REFUSED:
        return False
    logger.warning("The sandbox's namespace check ended with exit %d", done.returncode)
    return None


class _HostFact:
    """A host-fact probe, kept for the process once it has answered yes or no. An unknown
    (``None``) is not kept: the next call asks again. ``cache_clear`` forgets the answer, as
    ``functools.lru_cache``'s does."""

    def __init__(self, probe: Callable[[], bool | None]) -> None:
        self._probe = probe
        self._known: bool | None = None
        functools.update_wrapper(self, probe)

    def __call__(self) -> bool | None:
        if self._known is None:
            self._known = self._probe()
        return self._known

    def cache_clear(self) -> None:
        self._known = None


@_HostFact
def _probe_unshare() -> bool | None:
    """Return True if user + mount namespaces work (Linux), and None when that is not known.

    Mirrors the SEQUENCE the real launcher uses: ``unshare(NEWUSER)`` first, then
    a SEPARATE ``unshare(NEWNS)``. This matters — some hardened kernels (Ubuntu
    23.10+ and the GitHub-hosted runners with
    ``kernel.apparmor_restrict_unprivileged_userns=1``) permit the *atomic*
    ``unshare(NEWUSER|NEWNS)`` but DENY a standalone ``unshare(NEWNS)`` once the
    process is already in an unprivileged user namespace. Probing with the combined
    flag gave a false positive on those hosts, so ``detect_backend()`` selected the
    namespace backend and the launcher then died at runtime with
    ``unshare(NEWNS) failed: errno 1`` — breaking every sandboxed script (hooks,
    scheduled scripts) in restricted containers/CI. The two-step probe fails honestly
    there, so the backend falls back to ``sandbox-exec``/``none`` instead. On a normal
    unprivileged Linux host the sequential calls both succeed (exactly what the
    launcher does in production), so this does not regress real sandboxing.
    The calls are made in a child of their own (:func:`_namespaces_take`).
    """
    if sys.platform != "linux":
        return False
    return _namespaces_take("user", "mount")


@_HostFact
def _probe_unshare_net() -> bool | None:
    """Return True if the launcher can give a command a network namespace of its own (Linux), and
    None when that is not known.

    The steps the launcher takes for a command whose run gives it no network, in its order:
    ``unshare(NEWUSER)``, then ``unshare(NEWNS)``, then ``unshare(NEWNET)``. A host can allow the
    first two and refuse the third (``user.max_net_namespaces`` at 0, a filter on the flag), and
    such a host can take no command's network away, so the command is refused before it is built
    rather than failing in the launcher. The calls are made in a child of their own
    (:func:`_namespaces_take`).
    """
    if sys.platform != "linux":
        return False
    return _namespaces_take("user", "mount", "net")


# ── The wrapper's OWN enforcement binaries ──
#
# `sandbox_exec_argv` execs two binaries of its own ahead of the child's argv: `env` (to
# scrub sensitive vars, which Seatbelt cannot express) and `sandbox-exec` (the enforcement
# itself). They used to be emitted as BARE NAMES, and the process that actually resolves
# them is the ceiling shim's `os.execvp` running in the CHILD — so the wrapper was resolving
# its own enforcement binaries through the environment of the process it was about to
# confine. That is wrong twice over:
#
#   (i) it breaks whenever the child's PATH is narrowed — a legitimate hardening posture —
#       and the child then dies at exec with ENOENT *before* any enforcement is applied,
#       reporting a bare `cannot exec 'env'` instead of the real startup cause; and
#  (ii) a PATH an agent can influence could shadow `env` or `sandbox-exec` and defeat the
#       confinement outright.
#
# So both are resolved HERE, by the wrapper, at argv-build time, against the POSIX system
# utility path only — never `$PATH`, and never the child's.
_ENFORCEMENT_PATH_FALLBACK = "/usr/bin:/bin:/usr/sbin:/sbin"


class SandboxEnforcementUnavailable(RuntimeError):
    """The sandbox this host offers cannot be applied to a command, so the command is refused.

    Raised instead of returning an argv that cannot enforce anything. For
    :func:`sandbox_exec_argv`, the host lacks a binary it needs: from the child's side a wrap
    that dies at ``exec`` is indistinguishable from a wrap that never confined anything, and the
    diagnostic it leaves names the shim rather than the cause. :func:`detect_backend` gates that
    case (the capability probe requires *both* binaries), so it is the floor for a direct call.
    For :func:`namespace_argv`, the desktop app cannot start the launcher on a Linux host whose
    namespaces work, and :func:`wrap_argv` raises it: the caller refuses the command with this
    message and never runs it unwrapped. So it does while the Linux namespace check has not
    answered (:data:`UNCHECKED`), for that call only. ``str()`` is the sentence the owner reads.
    """


class SandboxCheckUnanswered(SandboxEnforcementUnavailable):
    """The check of whether this host's sandbox works has not answered (:data:`UNCHECKED`), so a
    command that would run in it is refused for this call. The next call checks again.
    ``str()`` is :data:`UNCHECKED_REFUSAL`."""


def _system_utility_path() -> str:
    """The POSIX standard utility path, independent of ``$PATH``.

    ``confstr("CS_PATH")`` is the OS's own answer to where the standard utilities live
    (``/usr/bin:/bin:/usr/sbin:/sbin`` on macOS). The static fallback is a floor for a
    platform without confstr, not a hardcoded answer: resolution still runs through
    ``shutil.which``, so a name absent from the image fails honestly rather than yielding a
    path that does not exist.
    """
    try:
        path = os.confstr("CS_PATH")
    except (OSError, ValueError):  # pragma: no cover - confstr is POSIX-universal
        path = None
    return path or _ENFORCEMENT_PATH_FALLBACK


def _resolve_enforcement_bin(name: str) -> str | None:
    """Resolve one of the wrapper's own binaries absolutely, or ``None`` if absent.

    Deliberately NOT memoised: this is two ``stat`` calls, not a subprocess like the host
    probes above, and a cache here would have to be invalidated by ``reset_backend`` to keep
    the probe tests honest.
    """
    return shutil.which(name, path=_system_utility_path())


#: How long the ``sandbox-exec`` probe may take to answer. It runs in about 20 ms (a median of
#: 20 ms one at a time and at most 78 ms sixteen at once, on a host at load 12, 2026-10-28), and an
#: unanswered probe costs the command that asked a refusal, so the bound is far past any run.
_SANDBOX_EXEC_PROBE_TIMEOUT = 30.0


@_HostFact
def _probe_sandbox_exec() -> bool | None:
    """Return True if macOS ``sandbox-exec`` actually works, and None when that is not known.

    Uses a file-based profile and runs what a real ``sandbox_exec_argv()`` wrap runs first, the
    resolved ``env`` (``env -i`` prints nothing and exits 0), so the check is of the wrap itself.
    It used to run this interpreter with ``-c pass``, which a real wrap never runs, and which the
    desktop app's frozen bundle refuses as an unknown command: there the probe always failed, so
    the macOS sandbox was never applied in the app.

    Both binaries the wrap execs are resolved through
    :func:`_resolve_enforcement_bin` — the system utility path, never ``$PATH`` — for the
    same reason the wrap itself does: an agent-influenceable ``$PATH`` must not be able to
    point the *capability probe* at a stand-in either.

    A missing binary, or a ``sandbox-exec`` that ran and exited non-zero, is a no, kept for the
    process, and the backend falls back as it always has. A probe that could not be made or did
    not finish (a timeout, a child that cannot start or was killed, a profile it could not write)
    is unknown: never kept and never read as no, which would turn the sandbox off
    (:func:`detect_backend`).
    """
    if sys.platform != "darwin":
        return False
    sb = _resolve_enforcement_bin("sandbox-exec")
    if sb is None:
        return False
    # Capability probes fail CLOSED (AGENTS.md §Shared conventions): the wrap also execs
    # ``env`` to scrub the child's environment, so a host missing *either* binary cannot be
    # wrapped at all. Refuse the capability here, with an explicit log, rather than letting
    # `detect_backend` select a backend whose argv would die at exec.
    env_bin = _resolve_enforcement_bin("env")
    if env_bin is None:
        logger.warning(
            "sandbox-exec is present but 'env' is not on the system utility path (%s) — "
            "the seatbelt wrap cannot scrub the child environment, so the backend is refused",
            _system_utility_path(),
        )
        return False
    try:
        fd, profile_path = tempfile.mkstemp(suffix=".sb", prefix="personalclaw_probe_")
    except OSError as exc:
        logger.warning("The sandbox-exec check could not write its profile: %s", exc)
        return None
    try:
        os.write(fd, b"(version 1)(allow default)")
        os.close(fd)
        r = subprocess.run(
            [sb, "-f", profile_path, env_bin, "-i"],
            capture_output=True,
            timeout=_SANDBOX_EXEC_PROBE_TIMEOUT,
        )
        if r.returncode < 0:
            logger.warning("The sandbox-exec check was ended by signal %d", -r.returncode)
            return None
        if r.returncode != 0:
            from personalclaw.security import mask_child_output

            logger.warning(
                "sandbox-exec probe failed (exit %d): %s",
                r.returncode,
                mask_child_output(r.stderr, limit=None),
            )
        return r.returncode == 0
    except Exception as exc:
        logger.warning("The sandbox-exec check did not answer: %s", exc)
        return None
    finally:
        try:
            os.unlink(profile_path)
        except OSError:
            pass


# ── SSH version probe ──


@functools.lru_cache(maxsize=1)
def _ssh_supports_accept_new() -> bool:
    """Return True if local ssh supports ``StrictHostKeyChecking=accept-new``.

    OpenSSH 7.5+ added the ``accept-new`` value (2017). Older releases
    silently treat it as ``yes`` and refuse new hosts. We probe ``ssh -V``
    once (cached) and parse the major.minor version from stderr.
    """
    try:
        result = subprocess.run(["ssh", "-V"], capture_output=True, timeout=2, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    text = (result.stderr or b"").decode(errors="replace")
    m = re.search(r"OpenSSH_(\d+)\.(\d+)", text)
    if not m:
        return False
    major, minor = int(m.group(1)), int(m.group(2))
    return (major, minor) >= (7, 5)


def _hidden_files(home: str, sandbox_level: str, *, realpath_only: bool) -> list[str]:
    """The single files a ``cc`` or ``strict`` sandbox hides from its child (none at another
    level): the credential files under the user's *home*, and the credential store's file in each
    PersonalClaw home the guards cover (``security.credential_store_paths``: the active home, and
    the default one) — both spellings of it unless *realpath_only*, for a home behind a symlink
    (``/tmp`` → ``/private/tmp``), since a Seatbelt rule matches the path the child names.

    The store's file is found from the home in use, not from ``$HOME``: spelled
    ``~/.personalclaw/.env``, the mask hid a file that does not exist on a home anywhere else, such
    as a container's ``/data``, and left the one in use readable.
    """
    if sandbox_level not in ("cc", "strict"):
        return []
    from personalclaw.security import credential_store_paths

    hidden = [os.path.join(home, f) for f in _CC_FILES]
    for store in credential_store_paths():
        real = os.path.realpath(store)
        hidden.extend([real] if realpath_only else [os.path.abspath(store), real])
    return list(dict.fromkeys(hidden))


# ── Backend: Linux namespace sandbox ──


#: The launcher's helpers that take no value from :func:`_build_launcher_script`, kept out of its
#: f-string: the scratch folder the bind sources come from, the flags a read-only remount keeps,
#: and the security log's fence (``owner_only.AUDIT_FENCED``).
_LAUNCHER_HELPERS = r'''
def _home_device():
    try:
        return os.stat(os.path.expanduser("~")).st_dev
    except OSError:
        return None


def _kept_flags(path):
    """The flags a read-only remount of the mount at *path* keeps from it: its nosuid, nodev and
    noexec. In a user namespace the kernel locks each of them on a mount that came from outside
    it, and a remount that would clear one is refused (EPERM): a scratch tmpfs is mounted
    nosuid,nodev, and so is many a home. statvfs reports them in the bits mount takes."""
    try:
        return os.statvfs(path).f_flag & (_MS_NOSUID | _MS_NODEV | _MS_NOEXEC)
    except OSError:
        return 0


def _remove_stale_scratch(parent):
    """Remove the scratch folders in *parent* whose launcher is no longer running."""
    try:
        names = os.listdir(parent)
    except OSError:
        return
    for name in names:
        if not name.startswith(SCRATCH_PREFIX):
            continue
        owner = name[len(SCRATCH_PREFIX):].split("_", 1)[0]
        if not owner.isdigit():
            continue
        try:
            os.kill(int(owner), 0)
            continue  # its launcher is still running
        except ProcessLookupError:
            pass
        except (OSError, OverflowError):
            # Cannot tell whose it is, so it stays. /dev/shm is shared, so a name here can be
            # anyone's, including one no pid could have, and that must not stop a launch.
            continue
        path = os.path.join(parent, name)
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid():
            shutil.rmtree(path, ignore_errors=True)


def _make_scratch():
    """This launch's folder for the bind sources, on the first usable tmpfs."""
    home_dev = _home_device()
    prefix = f"{SCRATCH_PREFIX}{os.getpid()}_"
    for candidate in RUNTIME_DIRS:
        try:
            if home_dev is not None and os.stat(candidate).st_dev == home_dev:
                continue  # same fs as HOME — no isolation, race still possible
            _remove_stale_scratch(candidate)
            return tempfile.mkdtemp(dir=candidate, prefix=prefix)
        except (OSError, ValueError):
            continue
    # No tmpfs: the system default tempdir (typically /tmp). That accepts the kernel-race risk
    # because no tmpfs is available — better to function (with the original regression risk)
    # than to refuse to start.
    _remove_stale_scratch(tempfile.gettempdir())
    return tempfile.mkdtemp(prefix=prefix)


def _is_audit_name(name):
    """Whether *name*, an entry at the top of a home, is one of the security log's that the fence
    holds (``owner_only.AUDIT_FENCED``): its key, its log, its archive, or a file the log adopts
    into its archive."""
    return (
        name == AUDIT_KEY
        or name in AUDIT_NAMES
        or any(fnmatch.fnmatchcase(name, p) for p in AUDIT_PATTERNS)
    )


def _audit_inodes(home):
    """The files *home*'s security-log entries are, by ``(device, inode)``, read before any of
    them is hidden: a hard link at the top of the home to one of them is that file, and is fenced
    with it."""
    found = set()
    try:
        names = os.listdir(home)
    except OSError:
        return found
    for name in names:
        if _is_audit_name(name):
            try:
                st = os.lstat(os.path.join(home, name))
            except OSError:
                continue
            found.add((st.st_dev, st.st_ino))
    return found


def _hide_audit_key(libc, scratch, home):
    """Bind an empty file of this launch's over *home*'s security-log key, when it has one, so the
    command reads nothing there: with the key a program in here could sign rows that pass the
    log's check. A key that cannot be hidden stops the command."""
    key = os.path.join(home, AUDIT_KEY)
    if not os.path.isfile(key):
        return
    fd, empty = tempfile.mkstemp(dir=scratch)
    os.close(fd)
    if libc.mount(empty.encode(), key.encode(), None, _MS_BIND, None) != 0:
        sys.exit(f"sandbox: could not hide the security log's key: errno {ctypes.get_errno()}")


def _fence_audit_home(libc, home, inodes):
    """Fence the security log of a home that is not the one in use (the owner's default home,
    beside a dev or a test one), as the home in use is fenced: *home* bound onto itself and made
    read-only, each entry in it bound back writable first except the log's own
    (:func:`_is_audit_name`) and the files *inodes* holds. Its log and archive then cannot be
    changed, no key can be made or replaced in it, and as a mount point it cannot be moved
    aside. A home that cannot be fenced stops the command."""
    if not os.path.isdir(home) or os.path.islink(home):
        return
    h = home.encode()
    if libc.mount(h, h, None, _MS_BIND | _MS_REC, None) != 0:
        sys.exit(f"sandbox: could not fence the security log: errno {ctypes.get_errno()}")
    for name in sorted(os.listdir(home)):
        path = os.path.join(home, name)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if _is_audit_name(name) or (st.st_dev, st.st_ino) in inodes:
            continue
        if stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode):
            p = path.encode()
            libc.mount(p, p, None, _MS_BIND | _MS_REC, None)
    readonly = _MS_BIND | _MS_REMOUNT | _MS_RDONLY | _kept_flags(home)
    if libc.mount(None, h, None, readonly, None) != 0:
        sys.exit(f"sandbox: could not fence the security log: errno {ctypes.get_errno()}")
'''


def _build_launcher_script(sandbox_level: str = "strict", *, network: bool = True) -> str:
    """Build a Python launcher script for the Linux namespace sandbox.

    The launcher is executed as a subprocess.  It:

    1. Forks a child.
    2. Child calls ``unshare(CLONE_NEWUSER)`` and signals the parent.
    3. Parent writes identity UID/GID map (``uid uid 1``) to
       ``/proc/<child>/{setgroups,uid_map,gid_map}`` and signals back.
    4. Child calls ``unshare(CLONE_NEWNS)``, and without *network* also
       ``unshare(CLONE_NEWNET)``: a network namespace of its own, whose one
       interface (its loopback) is down, so no address is reachable from it,
       this machine's own included. It never runs the command when that fails.
    5. Child sets mount propagation private, bind-mounts empty dirs over
       credential paths, scrubs env vars, and ``exec``s the real command.

    The child retains the real UID/GID — no UID 0, no UID 65534.
    """
    home = str(Path.home())
    uid = os.getuid()
    gid = os.getgid()
    if sandbox_level == "standard":
        dirs = _STANDARD_DIRS
    elif sandbox_level == "cc":
        dirs = _CC_DIRS
    else:
        dirs = _STRICT_DIRS
    expose_files = _CC_EXPOSE_FILES if sandbox_level == "cc" else []
    env_prefixes = list(_SENSITIVE_ENV_PREFIXES)
    if sandbox_level in ("cc", "strict"):
        # Block agent subprocesses from reading credentials via os.environ
        # (the file-level bind-mount of the credential store hides them on disk;
        # config/loader.py seeds them into os.environ for trusted children
        # only — sandboxed agents must not see them either way).
        env_prefixes = env_prefixes + list(_AGENT_DENIED_ENV_KEYS)
    hide_ssh = sandbox_level == "strict"
    dirs_json = json.dumps([os.path.join(home, d) for d in dirs])
    # A bind hides the file itself, whatever the path the child names, so one spelling is enough.
    files_json = json.dumps(_hidden_files(home, sandbox_level, realpath_only=True))
    expose_json = json.dumps([(os.path.join(home, f), f.split("/")[-1]) for f in expose_files])
    env_prefixes_json = json.dumps(env_prefixes)
    ssh_dir = json.dumps(os.path.join(home, ".ssh"))
    ssh_known_hosts = json.dumps(os.path.join(home, ".ssh", "known_hosts"))
    owner_home, owner_only_names = _owner_only_home()
    owner_home_json = json.dumps(owner_home)
    owner_only_names_json = json.dumps(owner_only_names)
    memory_json = json.dumps(_memory_fence(realpath_only=True))
    memory_hidden_json = json.dumps(_memory_hidden(realpath_only=True))
    audit_json, audit_pinned = _audit_launch()
    pinned = dict.fromkeys(_pinned_dirs(realpath_only=True, include_home=False) + audit_pinned)
    pinned_json = json.dumps(sorted(pinned, key=lambda p: p.count(os.sep)))
    strict_host_key_opt = (
        " -o StrictHostKeyChecking=accept-new" if _ssh_supports_accept_new() else ""
    )

    return f'''#!/usr/bin/env python3
"""Namespace sandbox launcher — spawned by PersonalClaw."""
import ctypes
import ctypes.util
import fnmatch
import os
import shutil
import signal
import stat
import sys
import tempfile

_CLONE_NEWUSER = 0x10000000
_CLONE_NEWNS   = 0x00020000
_CLONE_NEWNET  = 0x40000000
_MS_BIND       = 4096
_MS_REC        = 16384
_MS_PRIVATE    = 1 << 18
_MS_RDONLY     = 1
_MS_NOSUID     = 2
_MS_NODEV      = 4
_MS_NOEXEC     = 8
_MS_REMOUNT    = 32

REAL_UID = {uid}
REAL_GID = {gid}
SENSITIVE_DIRS = {dirs_json}
SENSITIVE_FILES = {files_json}
EXPOSE_FILES = {expose_json}
ENV_PREFIXES = {env_prefixes_json}
SSH_DIR = {ssh_dir}
SSH_KNOWN_HOSTS = {ssh_known_hosts}
HIDE_SSH = {hide_ssh}
OWNER_HOME = {owner_home_json}
OWNER_ONLY_NAMES = {owner_only_names_json}
PINNED = {pinned_json}
MEMORY_FOLDERS = {memory_json}
MEMORY_HIDDEN = {memory_hidden_json}
NO_NETWORK = {not network}
AUDIT_HOMES, AUDIT_KEY, AUDIT_NAMES, AUDIT_PATTERNS = {audit_json}

# The tmpfs the empty bind sources come from, first usable one wins. Same-fs binds (e.g. /tmp
# on ext4 over ~/.personalclaw/.env on ext4) can corrupt the target's host directory entry via
# a kernel propagation race when the private NS is torn down — leaving the host file pointing
# at the empty source inode permanently. Cross-fs binds use distinct inode spaces and cannot
# leak that way.
RUNTIME_DIRS = [f"/run/user/{{REAL_UID}}", "/dev/shm"]
# Each launch keeps its bind sources in one folder of its own, named for the launcher's pid,
# and removes it when its command exits. A launcher that was killed (a timeout signals the
# whole group) cannot, so each launch first removes the folders of launchers that are gone.
SCRATCH_PREFIX = "personalclaw_sb_"


def _load_libc():
    """The two syscalls the child needs. Loaded when a launch runs, not at import: ``unshare``
    is Linux-only, and the launcher is also loaded to be driven with them stood in for."""
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    libc.mount.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
        ctypes.c_ulong, ctypes.c_void_p,
    ]
    libc.mount.restype = ctypes.c_int
    libc.unshare.argtypes = [ctypes.c_int]
    libc.unshare.restype = ctypes.c_int
    return libc


{_LAUNCHER_HELPERS}


def _write_id_maps(pid):
    """Map the child's user namespace onto the real UID/GID, one to one."""
    with open(f"/proc/{{pid}}/setgroups", "w") as f:
        f.write("deny")
    with open(f"/proc/{{pid}}/uid_map", "w") as f:
        f.write(f"{{REAL_UID}} {{REAL_UID}} 1\\n")
    with open(f"/proc/{{pid}}/gid_map", "w") as f:
        f.write(f"{{REAL_GID}} {{REAL_GID}} 1\\n")


def main():
    argv = sys.argv[1:]
    if not argv:
        sys.exit("sandbox_launcher: no command given")

    libc = _load_libc()
    scratch = _make_scratch()
    # Two pipes for parent↔child synchronization
    c2p_r, c2p_w = os.pipe()  # child signals "unshare done"
    p2c_r, p2c_w = os.pipe()  # parent signals "maps written"

    pid = os.fork()

    if pid > 0:
        # ── Parent: write identity UID/GID map, wait, then remove the bind sources ──
        caught = []

        def _forward(signum, _frame):
            # A stop meant for the command reaches it, and the parent lives to clean up.
            caught.append(signum)
            try:
                os.kill(pid, signum)
            except OSError:
                pass

        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(signum, _forward)
        try:
            os.close(c2p_w)
            os.close(p2c_r)
            if os.read(c2p_r, 1):  # the child did unshare(NEWUSER); b"" means it is gone
                _write_id_maps(pid)
                os.write(p2c_w, b"x")  # signal child to proceed
            os.close(c2p_r)
            os.close(p2c_w)
            _, status = os.waitpid(pid, 0)
            code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else 1
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        if caught:
            # End the way the stop asked, so the caller reads the same exit it always did.
            signal.signal(caught[0], signal.SIG_DFL)
            os.kill(os.getpid(), caught[0])
        sys.exit(code)
    else:
        # ── Child: unshare, wait for maps, mount, exec ──
        os.close(c2p_r)
        os.close(p2c_w)

        # Step 1: enter user namespace
        if libc.unshare(_CLONE_NEWUSER) != 0:
            sys.exit(f"sandbox: unshare(NEWUSER) failed: errno {{ctypes.get_errno()}}")
        os.write(c2p_w, b"x")  # tell parent
        os.close(c2p_w)
        os.read(p2c_r, 1)  # wait for maps
        os.close(p2c_r)

        # Step 2: enter mount namespace (now we have a mapped UID)
        if libc.unshare(_CLONE_NEWNS) != 0:
            sys.exit(f"sandbox: unshare(NEWNS) failed: errno {{ctypes.get_errno()}}")

        # Step 3, for a command whose run gives it no network: a network namespace of its own,
        # which has only a loopback interface that is down, so nothing is reachable from it.
        if NO_NETWORK and libc.unshare(_CLONE_NEWNET) != 0:
            sys.exit(f"sandbox: unshare(NEWNET) failed: errno {{ctypes.get_errno()}}")

        # Private mount propagation
        libc.mount(None, b"/", None, _MS_REC | _MS_PRIVATE, None)
        audit_inodes = {{home: _audit_inodes(home) for home in AUDIT_HOMES}}

        # Pre-read files that must survive dir hiding
        expose_data = {{}}
        for src_path, filename in EXPOSE_FILES:
            if os.path.isfile(src_path):
                with open(src_path, "rb") as fh:
                    expose_data[src_path] = fh.read()

        # Bind-mount empty dirs over credential paths (per-dir tmpdir to
        # prevent content leaking across mounts via shared backing dir).
        for d in SENSITIVE_DIRS:
            target = d.encode()
            if os.path.isdir(target):
                per_dir_empty = tempfile.mkdtemp(dir=scratch).encode()
                libc.mount(per_dir_empty, target, None, _MS_BIND, None)

        # Restore selectively exposed files into the now-empty mounts
        for src_path, filename in EXPOSE_FILES:
            if src_path in expose_data:
                parent = os.path.dirname(src_path)
                dest = os.path.join(parent, filename)
                with open(dest, "wb") as fh:
                    fh.write(expose_data[src_path])
                os.chmod(dest, 0o444)

        # Bind-mount empty files over individual sensitive files. The empty file comes from
        # this launch's scratch, on a tmpfs (cross-fs) when there is one, so the bind cannot
        # corrupt the target's host directory entry on namespace exit.
        for f in SENSITIVE_FILES:
            target = f.encode()
            if os.path.isfile(target):
                fd, empty_path = tempfile.mkstemp(dir=scratch)
                os.close(fd)
                libc.mount(empty_path.encode(), target, None, _MS_BIND, None)

        # .ssh: hide keys but expose known_hosts content (strict only)
        if HIDE_SSH and os.path.isdir(SSH_DIR):
            kh_data = b""
            if os.path.isfile(SSH_KNOWN_HOSTS):
                with open(SSH_KNOWN_HOSTS, "rb") as fh:
                    kh_data = fh.read()
            # Cross-fs source for the same kernel-race reason as SENSITIVE_DIRS and
            # SENSITIVE_FILES above.
            ssh_tmp = tempfile.mkdtemp(dir=scratch).encode()
            libc.mount(ssh_tmp, SSH_DIR.encode(), None, _MS_BIND, None)
            if kh_data:
                with open(os.path.join(SSH_DIR, "known_hosts"), "wb") as fh:
                    fh.write(kh_data)

        # The security log's key in each home it is fenced for, at every level (`owner_only`).
        for home in AUDIT_HOMES:
            _hide_audit_key(libc, scratch, home)

        # The home's owner-only paths (`owner_only`), fenced by the home's own entries rather
        # than by whichever files are there when the shell starts. A bind on one
        # file holds that inode: it cannot hold a name that does not exist yet, and the kernel
        # dissolves it the moment the owner's side replaces the file (every config save writes
        # a new file and renames it over the old one). So the home is bound onto itself and made
        # read-only, and every entry already in it is bound back writable first — except the
        # owner-only ones. An owner-only file or folder is then refused whether it exists or
        # not, and however often it is replaced; what the shell cannot do is add, remove or
        # rename an entry at the top of the home, which is PersonalClaw's own to lay out.
        #
        # A bind is also what pins a folder: a mount point cannot be renamed or removed. The
        # home is one once it is bound, and PINNED — every folder above it the owner could
        # rename — is bound onto itself, so the home cannot be moved aside and made again with
        # other contents under the same path.
        for target in PINNED:
            if os.path.isdir(target) and not os.path.islink(target):
                t = target.encode()
                libc.mount(t, t, None, _MS_BIND | _MS_REC, None)
        try:
            os.makedirs(OWNER_HOME, mode=0o700, exist_ok=True)
        except OSError:
            pass
        # The memory folders fenced below are made first when they are missing: they are kept in
        # the home's workspace, an entry at the top of the home, and once the home is fenced no
        # entry can be added there, so a home with no workspace yet could fence none of them.
        for target in dict.fromkeys(MEMORY_FOLDERS + MEMORY_HIDDEN):
            try:
                os.makedirs(target, mode=0o700, exist_ok=True)
            except OSError as exc:
                sys.exit(f"sandbox: could not fence memory: {{exc.strerror or exc}}")
        if os.path.isdir(OWNER_HOME) and not os.path.islink(OWNER_HOME):
            fenced = set(audit_inodes.get(OWNER_HOME, ()))
            for name in OWNER_ONLY_NAMES:
                try:
                    st = os.lstat(os.path.join(OWNER_HOME, name))
                    fenced.add((st.st_dev, st.st_ino))
                except OSError:
                    pass
            h = OWNER_HOME.encode()
            if libc.mount(h, h, None, _MS_BIND | _MS_REC, None) != 0:
                sys.exit(f"sandbox: could not fence the home: errno {{ctypes.get_errno()}}")
            for name in sorted(os.listdir(OWNER_HOME)):
                if name in OWNER_ONLY_NAMES or _is_audit_name(name):
                    continue
                path = os.path.join(OWNER_HOME, name)
                try:
                    st = os.lstat(path)
                except OSError:
                    continue
                # A link is left as it is: a bind follows it, so binding a link to an owner-only
                # path would open that path. A hard link to an owner-only file is the same file.
                if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
                    continue
                if (st.st_dev, st.st_ino) in fenced:
                    continue
                p = path.encode()
                libc.mount(p, p, None, _MS_BIND | _MS_REC, None)
            readonly = _MS_BIND | _MS_REMOUNT | _MS_RDONLY | _kept_flags(OWNER_HOME)
            if libc.mount(None, h, None, readonly, None) != 0:
                sys.exit(f"sandbox: could not fence the home: errno {{ctypes.get_errno()}}")
        for home in AUDIT_HOMES:
            if home != OWNER_HOME:
                _fence_audit_home(libc, home, audit_inodes[home])

        # Long-term memory, for a command started for work that may change none of it: each
        # memory folder (made above when it was missing) is bound onto itself read-only, so
        # nothing in it is written, added or removed from in here, and as a mount point it stays
        # where it is (the folder holding it is an entry at the top of the home, fixed above). For
        # work that may read none of it, an empty folder of this launch's is bound over it
        # read-only instead, so nothing in it is read either. One that cannot be fenced stops the
        # command.
        for target in dict.fromkeys(MEMORY_FOLDERS + MEMORY_HIDDEN):
            t = target.encode()
            source = tempfile.mkdtemp(dir=scratch).encode() if target in MEMORY_HIDDEN else t
            if (
                not os.path.isdir(target)
                or os.path.islink(target)
                or libc.mount(source, t, None, _MS_BIND | _MS_REC, None) != 0
                or libc.mount(
                    None, t, None, _MS_BIND | _MS_REMOUNT | _MS_RDONLY | _kept_flags(target), None
                )
                != 0
            ):
                sys.exit(f"sandbox: could not fence memory: errno {{ctypes.get_errno()}}")

        # Scrub sensitive env vars
        for key in list(os.environ):
            for prefix in ENV_PREFIXES:
                if key.startswith(prefix):
                    del os.environ[key]
                    break

        # Fix /etc/ssh/ssh_config.d/ ownership issue: root-owned files
        # appear as nobody:nobody inside the user namespace because UID 0
        # is unmapped. SSH refuses to load them. Bypass with -F /dev/null.
        if not os.environ.get("GIT_SSH_COMMAND"):
            os.environ["GIT_SSH_COMMAND"] = (
                "ssh -F /dev/null -o IdentityFile=~/.ssh/id_rsa"
                " -o IdentityFile=~/.ssh/id_ecdsa"
                " -o IdentityFile=~/.ssh/id_ed25519"
                " -o UserKnownHostsFile=~/.ssh/known_hosts"
                "{strict_host_key_opt}"
            )

        os.execvp(argv[0], argv)

if __name__ == "__main__":
    main()
'''


def _resolve_real_agent_bin(name: str) -> str:
    """Resolve *name* to an absolute path, or return it unchanged.

    The launcher script bind-mounts empty dirs over credential paths
    (``~/.aws``, ``~/.ssh``, etc.) before exec. If the agent binary lives
    under a hidden directory (e.g. an npm/pip user-site install in
    ``~/.local/bin``), a bare-name ``execvp`` would walk ``$PATH`` *after*
    the mounts hid it and fail. Resolving here, before namespace entry,
    pins the inode so the child can exec it regardless of what the
    in-namespace ``$PATH`` reveals.

    Already-absolute paths and unresolvable names pass through unchanged.
    """
    if os.path.isabs(name):
        return name
    resolved = shutil.which(name)
    return resolved if resolved else name


#: What the desktop app says it cannot do when a command would run in the Linux sandbox
#: (``python_children.refusal``). The command is refused, never run outside it.
NAMESPACE_REFUSAL = "start the Linux sandbox this command runs in, so it was not run"


def namespace_argv(
    argv: list[str], sandbox_level: str = "strict", *, network: bool = True
) -> list[str]:
    """Wrap *argv* via the Python namespace launcher.

    The launcher forks, the parent writes identity UID/GID maps, and the
    child bind-mounts empty dirs over credential paths before exec.
    The child retains the real UID/GID. Without *network* the child also
    gets a network namespace of its own, with nothing reachable from it.

    The launcher is a generated script run by this interpreter, which the desktop app does not
    have: its bundle's executable runs the CLI and nothing else (``python_children``). There the
    command is refused before anything is written or started, and it never runs without the
    sandbox: a host whose namespaces work gets them, or gets no command at all.

    Raises:
        SandboxEnforcementUnavailable: in the desktop app, with the sentence saying so.
    """
    from personalclaw import python_children

    if not python_children.available():
        raise SandboxEnforcementUnavailable(python_children.refusal(NAMESPACE_REFUSAL))
    real_argv = list(argv)
    if real_argv:
        real_argv[0] = _resolve_real_agent_bin(real_argv[0])

    _make_the_audit_key()
    _make_the_audit_spool()
    script = _build_launcher_script(sandbox_level, network=network)
    fd, path = tempfile.mkstemp(suffix=".py", prefix="personalclaw_sandbox_")
    os.write(fd, script.encode())
    os.close(fd)
    os.chmod(path, 0o700)

    return [sys.executable, path, *real_argv]


# ── Backend: macOS sandbox-exec ──

_SEATBELT_PROFILE = """\
(version 1)
(allow default)
{deny_rules}
"""


def _build_seatbelt_profile(sandbox_level: str = "strict", *, network: bool = True) -> str:
    """Build a Seatbelt .sb profile denying reads of sensitive dirs, and without *network* every
    network operation as well."""
    home = str(Path.home())
    if sandbox_level == "standard":
        dirs = _STANDARD_DIRS
    elif sandbox_level == "cc":
        # On macOS, don't hide .aws — credential_process and SSO token
        # caches live under .aws/ and Seatbelt can't do partial exposure
        # as cleanly as Linux bind mounts. Deny patterns still block LLM
        # tool reads of credential files.
        dirs = [d for d in _CC_DIRS if d != ".aws"]
    else:
        dirs = _STRICT_DIRS
    expose_files = _CC_EXPOSE_FILES if sandbox_level == "cc" else []
    expose_abs = {os.path.join(home, f) for f in expose_files}
    rules: list[str] = []
    for d in dirs:
        target = os.path.join(home, d)
        escaped = target.replace('"', '\\"')
        # Check if any exposed files live under this dir
        exposed_in_dir = [f for f in expose_abs if f.startswith(target + "/")]
        if exposed_in_dir:
            exceptions = " ".join(
                f'(require-not (literal "{f.replace(chr(34), chr(92)+chr(34))}"))'
                for f in exposed_in_dir
            )
            rules.append(f'(deny file-read* (require-all (subpath "{escaped}") {exceptions}))')
        else:
            rules.append(f'(deny file-read* (subpath "{escaped}"))')
    for target in _hidden_files(home, sandbox_level, realpath_only=False):
        escaped = target.replace('"', '\\"')
        rules.append(f'(deny file-read* (literal "{escaped}"))')

    # .ssh: deny all access except reading known_hosts (strict only)
    if sandbox_level == "strict":
        ssh_dir = os.path.join(home, ".ssh")
        ssh_escaped = ssh_dir.replace('"', '\\"')
        ssh_kh = os.path.join(ssh_dir, "known_hosts")
        ssh_kh_escaped = ssh_kh.replace('"', '\\"')
        rules.append(
            f'(deny file-read* (require-all (subpath "{ssh_escaped}")'
            f' (require-not (literal "{ssh_kh_escaped}"))))'
        )
        rules.append(f'(deny file-write* (subpath "{ssh_escaped}"))')

    # The home's owner-only paths (`owner_only`): never written from in here, at any level. The
    # kernel refuses the write whatever the command says, which is what no reading
    # of its text can promise. Both spellings of each path, because the home can sit behind a
    # symlink (`/tmp` → `/private/tmp`) and the profile matches the path the write names.
    for target, is_dir in _owner_only_targets():
        escaped = target.replace('"', '\\"')
        rules.append(f'(deny file-write* ({"subpath" if is_dir else "literal"} "{escaped}"))')
    # A loop's own records (`owner_only.LOOP`): the loops' root, every entry in it (a loop's folder
    # as a whole, the loops' database) and, in each loop's folder, its records, never written from
    # in here, at any level. By pattern, since a loop's folder and a steer file are made after the
    # shell starts; the profile's patterns match regardless of case, as the disk opens a name. The
    # rest of a loop's folder stays its workers' to write. On Linux the screen holds them alone.
    rules.extend(_loop_record_rules())
    # The owner's own files that make her tools run commands as her (`owner_only.owners_own`: her
    # git settings, her shells' startup files), at any level, and each folder that could move
    # one aside (`_owners_own_fence`). A repository's own settings and hooks are not here: git
    # writes those itself in the agent's ordinary work, and this rule could not tell the two.
    own_files, own_folders = _owners_own_fence()
    for target in [*own_files, *own_folders]:
        escaped = target.replace('"', '\\"')
        rules.append(f'(deny file-write* (literal "{escaped}"))')
    # The places whose entries run at the owner's login (`owner_only.login_places`), whole, and
    # each folder above one that exists and could move it aside (`_login_fence`).
    login_dirs, login_folders = _login_fence()
    for target in login_dirs:
        escaped = target.replace('"', '\\"')
        rules.append(f'(deny file-write* (subpath "{escaped}"))')
    for target in login_folders:
        escaped = target.replace('"', '\\"')
        rules.append(f'(deny file-write* (literal "{escaped}"))')
    # Long-term memory, never written from in here by a command started for work that may change
    # none of it (`_memory_fence`), nor read by one started for work that may read none of it
    # (`_memory_hidden`), at any level. The folder that holds the memory folders keeps its own
    # entry too, as the home does below, so they stay at the paths these rules name.
    hidden = _memory_hidden(realpath_only=False)
    memory = list(dict.fromkeys(_memory_fence(realpath_only=False) + hidden))
    for target in hidden:
        escaped = target.replace('"', '\\"')
        rules.append(f'(deny file-read* (subpath "{escaped}"))')
    for target in memory:
        escaped = target.replace('"', '\\"')
        rules.append(f'(deny file-write* (subpath "{escaped}"))')
    for target in dict.fromkeys(os.path.dirname(t) for t in memory):
        escaped = target.replace('"', '\\"')
        rules.append(f'(deny file-write* (literal "{escaped}"))')
    # The security log of each home it is fenced for (`owner_only.AUDIT_FENCED`), at any level.
    rules.extend(_audit_rules())
    # The home, and every folder above it the owner could rename, cannot itself be renamed,
    # removed or re-moded from in here: the rules above name paths, and moving the home aside,
    # editing it there and moving it back would otherwise walk every one of them. Entries inside
    # the folders are unaffected — a literal names the folder alone.
    for target in _pinned_dirs(realpath_only=False, include_home=True):
        escaped = target.replace('"', '\\"')
        rules.append(f'(deny file-write* (literal "{escaped}"))')

    # A command whose run gives it no network: every connection, listening socket and name lookup
    # is refused, to this machine's own addresses and to a local socket alike, since macOS gives
    # a process no network of its own the way a Linux namespace does.
    if not network:
        rules.append("(deny network*)")

    return _SEATBELT_PROFILE.format(deny_rules="\n".join(rules))


#: What a sandbox profile's pattern reads as other than itself.
_PATTERN_SPECIALS = frozenset(".^$*+?()[]{}|\\")


def _as_pattern(text: str) -> str:
    """*text* as a profile pattern that matches it and nothing else."""
    return "".join(f"\\{c}" if c in _PATTERN_SPECIALS else c for c in text)


def _loop_record_rules() -> list[str]:
    """The profile's rules for a loop's own records (`owner_only.LOOP`), for each spelling of the
    loops' root: the root itself, every entry in it, each loop's record files (one task's steer by
    its name rule) and everything in its record folders."""
    from personalclaw.owner_only import LOOP_RECORD_DIRS, LOOP_RECORD_FILES, loop_roots

    files = "|".join([*map(_as_pattern, LOOP_RECORD_FILES), "guidance_[^/]+\\.txt"])
    folders = "|".join(map(_as_pattern, LOOP_RECORD_DIRS))
    rules: list[str] = []
    for root in loop_roots():
        if '"' in root:
            continue  # a profile cannot name it; the screen and the tools still hold it
        at = _as_pattern(root)
        rules += [
            f'(deny file-write* (literal "{root}"))',
            f'(deny file-write* (regex #"^{at}/[^/]+$"))',
            f'(deny file-write* (regex #"^{at}/[^/]+/({files})$"))',
            f'(deny file-write* (regex #"^{at}/[^/]+/({folders})(/.*)?$"))',
        ]
    return rules


def _owner_only_home() -> tuple[str, list[str]]:
    """The home's real path and the names of its owner-only entries (`owner_only`)."""
    from personalclaw.owner_only import OWNER_ONLY_DIRS, OWNER_ONLY_FILES, owner_only_paths

    paths = owner_only_paths()
    home = os.path.realpath(str(paths[0].parent)) if paths else ""
    return home, sorted({*OWNER_ONLY_FILES, *OWNER_ONLY_DIRS})


def _pinned_dirs(*, realpath_only: bool, include_home: bool) -> list[str]:
    """The folders whose own entry must not change from inside the sandbox: the home (when
    *include_home*) and each folder above it that the owner could rename — one whose parent
    they own or may write. Both spellings of each unless *realpath_only*, for a home behind a
    symlink (`/tmp` → `/private/tmp`)."""
    home, _names = _owner_only_home()
    if not home:
        return []
    from personalclaw.owner_only import owner_only_paths

    spellings = {home}
    if not realpath_only:
        spellings.add(os.path.abspath(str(owner_only_paths()[0].parent)))
    out: list[str] = []
    for spelling in sorted(spellings):
        if include_home:
            out.append(spelling)
        out.extend(_renameable_from(spelling))
    ordered = list(dict.fromkeys(p for p in out if include_home or p not in spellings))
    # Outermost first, so a folder is bound before anything inside it.
    return sorted(ordered, key=lambda p: p.count(os.sep))


def _renameable_from(folder: str) -> list[str]:
    """*folder* and each folder above it that the owner could rename: one whose parent they own
    or may write. A path rule names a path, so such a folder could be moved aside, edited there
    and moved back past every rule that names something inside it."""
    uid = os.getuid()
    out: list[str] = []
    current = folder
    while True:
        parent = os.path.dirname(current)
        if parent == current:
            break
        try:
            renameable = os.stat(parent).st_uid == uid or os.access(parent, os.W_OK)
        except OSError:
            renameable = False
        if renameable:
            out.append(current)
        current = parent
    return out


def _owners_own_fence() -> tuple[list[str], list[str]]:
    """What the macOS profile holds of the owner's own files that make her tools run commands
    (``owner_only.owners_own``: her git settings and her shells' startup files): each one in her
    home folder itself, in every spelling a write can name it by (as her tools name it, and the
    real file a link there leads to, as a dotfiles folder's), and every folder above those she
    could rename, so none can be moved aside, edited and moved back.

    The ones deeper down (``git/config`` and fish's, in ``~/.config``) are left to the screen:
    holding them would mean refusing to make ``~/.config`` where it is missing, which many programs
    do on their first run. A git settings file the environment names in place of the usual one
    (``owner_only.named_git_settings``) is held wherever it is: the owner keeps it there."""
    from personalclaw.owner_only import named_git_settings, owners_own

    home = os.path.abspath(str(Path.home()))
    elsewhere = {os.path.abspath(path) for path in named_git_settings()}
    files: list[str] = []
    for path, is_dir, _kind in owners_own():
        named = os.path.abspath(path)
        if not is_dir and (os.path.dirname(named) == home or named in elsewhere):
            files.extend((named, os.path.realpath(named)))
    files = list(dict.fromkeys(files))
    folders = [folder for target in files for folder in _renameable_from(os.path.dirname(target))]
    return files, list(dict.fromkeys(folders))


def _login_fence() -> tuple[list[str], list[str]]:
    """What the macOS profile holds of the places whose entries run at the owner's login
    (``owner_only.login_places``): each one whole (a folder and all in it, or a file), in both
    spellings, and every folder above one that exists and that she could rename, so none can be
    moved aside, filled and moved back. A folder above that does not exist yet is left out: holding
    it would refuse making it (a first ``~/.config``), and nothing in it can be moved aside."""
    from personalclaw.owner_only import login_places

    places: list[str] = []
    for path, _is_dir, _kind in login_places():
        named = os.path.abspath(path)
        places.extend((named, os.path.realpath(named)))
    places = list(dict.fromkeys(places))
    folders = [
        folder
        for place in places
        for folder in _renameable_from(os.path.dirname(place))
        if os.path.isdir(folder)
    ]
    return places, list(dict.fromkeys(folders))


def _memory_fence(*, realpath_only: bool) -> list[str]:
    """The memory folders a command started now may not write (``memory.memory_folders``: the
    home's memory documents and every working folder's memory), each in both of its spellings
    unless *realpath_only*: all of them when the work the command is started for may change none of
    your memory (``memory_writes.changes_no_memory``: an Incognito or Temporary chat's, an app's
    not given your memory, a turn someone other than you asked for), none for any other. Asked when
    the command is wrapped, in its work: an agent CLI started then keeps the answer for as long as
    its process lives."""
    from personalclaw import memory_writes

    if not memory_writes.changes_no_memory():
        return []
    return _memory_folders(realpath_only=realpath_only)


def _memory_hidden(*, realpath_only: bool) -> list[str]:
    """The memory folders a command started now may not read either (:func:`_memory_fence`'s
    folders, spelled as it spells them): all of them when the work the command is started for may
    read none of your memory (``memory_reads.memory_read_refusal``: a Temporary chat's, an app's
    not given your memory), none for any other. Asked when the command is wrapped, in its work."""
    from personalclaw import memory_reads

    if not memory_reads.memory_read_refusal():
        return []
    return _memory_folders(realpath_only=realpath_only)


def _memory_folders(*, realpath_only: bool) -> list[str]:
    """The memory folders (``memory.memory_folders``), each in both of its spellings unless
    *realpath_only*."""
    from personalclaw import memory

    out: list[str] = []
    for folder in memory.memory_folders():
        real = os.path.realpath(folder)
        out.extend([real] if realpath_only else [os.path.abspath(folder), real])
    return list(dict.fromkeys(out))


def _owner_only_targets() -> list[tuple[str, bool]]:
    """Every one of the home's owner-only paths (`owner_only`) as ``(path, is_dir)``, in each
    spelling it can be written by — its absolute and its real path — for the sandbox to deny writes
    to."""
    from personalclaw.owner_only import OWNER_ONLY_DIRS, owner_only_paths

    out: list[tuple[str, bool]] = []
    for path in owner_only_paths():
        is_dir = path.name in OWNER_ONLY_DIRS
        for spelling in dict.fromkeys((os.path.abspath(str(path)), os.path.realpath(str(path)))):
            out.append((spelling, is_dir))
    return out


def _audit_homes() -> tuple[str, list[str]]:
    """The real path of the home in use, and of each home whose security log the fence holds
    (``owner_only.audit_homes``: the one in use, and the default one when that is another)."""
    from personalclaw.owner_only import audit_homes

    active = _owner_only_home()[0]
    return active, list(dict.fromkeys(os.path.realpath(home) for home in audit_homes()))


def _audit_launch() -> tuple[str, list[str]]:
    """What the Linux launcher fences of the security log (``owner_only.AUDIT_FENCED``), as the
    JSON of its four constants (the homes' real paths, the key's name, the other names, the
    patterns), and the folders above each home besides the one in use that the owner could rename,
    for its PINNED: that home is bound onto itself whole, which pins it, but not what holds it."""
    from personalclaw.owner_only import AUDIT_FENCED, AUDIT_KEY

    active, homes = _audit_homes()
    names = [e.name for e in AUDIT_FENCED if not e.pattern and e.name != AUDIT_KEY]
    patterns = [e.name for e in AUDIT_FENCED if e.pattern]
    pinned = [p for home in homes if home != active for p in _renameable_from(home) if p != home]
    return json.dumps([homes, AUDIT_KEY, names, patterns]), pinned


def _audit_rules() -> list[str]:
    """The Seatbelt rules for the security log of each home the fence holds
    (``owner_only.AUDIT_FENCED``), at every level: the key neither read nor written, the log and
    the files the log adopts into its archive never written, the archive folder whole, in both
    spellings of each home (as named, and its real path). A home besides the one in use that is
    there is pinned with the folders above it the owner could rename, as the home in use is
    (:func:`_pinned_dirs`): the rules name paths, and a home moved aside would walk them all.

    The spool's own entry is held where it is too, while the files in it stay written: the
    gateway reads the spool by its name (``sel_intake.take_in_spool``)."""
    from personalclaw.owner_only import AUDIT_FENCED, AUDIT_SPOOL, audit_homes

    active = _owner_only_home()[0]
    rules: list[str] = []
    for home in audit_homes():
        spellings = list(dict.fromkeys((os.path.abspath(home), os.path.realpath(home))))
        for spelling in spellings:
            for entry in AUDIT_FENCED:
                if entry.pattern:
                    pattern = _seatbelt_regex(spelling + os.sep, entry.name)
                    rules.append(f'(deny file-write* (regex #"{pattern}"))')
                    continue
                kind = "subpath" if entry.is_dir else "literal"
                target = os.path.join(spelling, entry.name).replace('"', '\\"')
                if entry.hidden:
                    rules.append(f'(deny file-read* ({kind} "{target}"))')
                rules.append(f'(deny file-write* ({kind} "{target}"))')
            spool = os.path.join(spelling, AUDIT_SPOOL).replace('"', '\\"')
            rules.append(f'(deny file-write* (literal "{spool}"))')
        if os.path.realpath(home) != active and os.path.isdir(home):
            for folder in dict.fromkeys(p for sp in spellings for p in [sp, *_renameable_from(sp)]):
                escaped = folder.replace('"', '\\"')
                rules.append(f'(deny file-write* (literal "{escaped}"))')
    return rules


#: The characters a Seatbelt regex reads as more than themselves.
_SEATBELT_REGEX_SPECIAL = frozenset("\\.^$|?*+()[]{}")


def _seatbelt_regex(folder: str, pattern: str) -> str:
    """A Seatbelt regex for the files in *folder* whose name *pattern* (an ``fnmatch`` pattern of
    literal text and ``*``) matches: *folder* and the pattern's text escaped, each ``*`` any run
    of characters but ``/``. A ``"`` in *folder*, which the profile's raw string cannot hold, is
    matched by any character: a wider deny, never a narrower one."""

    def literal(text: str) -> str:
        return "".join(
            "." if c == '"' else f"\\{c}" if c in _SEATBELT_REGEX_SPECIAL else c for c in text
        )

    name = "[^/]*".join(literal(part) for part in pattern.split("*"))
    return f"^{literal(folder)}{name}$"


def _make_the_audit_key() -> None:
    """Make the security log's key of the home in use when it has none, before a launch hides it:
    the Linux launcher can hide only a file that is there, and a key the gateway made while the
    command ran would be one the command could read. Best effort, and only for a home that is
    there: a key that cannot be made here cannot be made from inside either, where the home is
    read-only."""
    from personalclaw.owner_only import AUDIT_KEY
    from personalclaw.sel import read_or_make_key

    home = _owner_only_home()[0]
    if not home or not os.path.isdir(home) or os.path.lexists(os.path.join(home, AUDIT_KEY)):
        return
    try:
        read_or_make_key(Path(home))
    except OSError as exc:
        logger.debug("could not make the security log's key before a launch: %s", exc)


def _make_the_audit_spool() -> None:
    """Make the security log's spool in the home in use when it has none, before a launch fences
    it: the fence holds the spool's own entry where it is (macOS refuses its making, removal or
    replacing; on Linux no entry is added at the top of the home), so a spool that is not there
    when the command starts cannot be made by it, and the rows its tool server reports while the
    gateway does not answer would have nowhere to go. Best effort, and only for a home that is
    there; an entry already under the spool's name is left as it is (the gateway takes rows only
    from a folder of its own, ``sel_intake``)."""
    from personalclaw.owner_only import AUDIT_SPOOL

    home = _owner_only_home()[0]
    if not home or not os.path.isdir(home):
        return
    try:
        os.mkdir(os.path.join(home, AUDIT_SPOOL), 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        logger.debug("could not make the security log's spool before a launch: %s", exc)


def sandbox_exec_argv(
    argv: list[str],
    sandbox_level: str = "strict",
    *,
    network: bool = True,
) -> tuple[list[str], str | None]:
    """Wrap *argv* with ``sandbox-exec -f <profile>``, a profile that without *network* denies
    the network too.

    Also scrubs sensitive env vars via ``env -u`` since Seatbelt only
    handles file-level deny rules, not environment variables.

    Both of the wrapper's own binaries (``env``, ``sandbox-exec``) are emitted as ABSOLUTE
    paths resolved by this function against the system utility path — see
    :func:`_resolve_enforcement_bin`. They must not be left as bare names for the child's
    ``execvp`` to resolve against the child's own ``$PATH``.

    Returns (new_argv, tmp_profile_path).  Caller should delete the
    profile file after the child exits.

    Raises:
        SandboxEnforcementUnavailable: either binary fails to resolve on the system utility path,
            so no enforceable argv exists. Resolved BEFORE the profile is written, so the
            refusal leaves no temp file behind.
    """
    env_bin = _resolve_enforcement_bin("env")
    sandbox_bin = _resolve_enforcement_bin("sandbox-exec")
    if env_bin is None or sandbox_bin is None:
        missing = [n for n, p in (("env", env_bin), ("sandbox-exec", sandbox_bin)) if p is None]
        raise SandboxEnforcementUnavailable(
            f"cannot build a sandbox-exec wrap: {', '.join(missing)} not found on the "
            f"system utility path ({_system_utility_path()})"
        )
    _make_the_audit_spool()
    profile = _build_seatbelt_profile(sandbox_level, network=network)
    fd, path = tempfile.mkstemp(suffix=".sb", prefix="personalclaw_sandbox_")
    os.write(fd, profile.encode())
    os.close(fd)
    # Build env -u flags for sensitive vars present in current env. cc/strict
    # additionally scrub agent-denied credential keys (Slack tokens, owner id)
    # since loader.py seeds them into os.environ for trusted children only.
    prefixes = list(_SENSITIVE_ENV_PREFIXES)
    if sandbox_level in ("cc", "strict"):
        prefixes.extend(_AGENT_DENIED_ENV_KEYS)
    unset_args: list[str] = []
    for key in os.environ:
        for prefix in prefixes:
            if key.startswith(prefix):
                unset_args.extend(["-u", key])
                break
    return [env_bin, *unset_args, sandbox_bin, "-f", path, *argv], path


# ── Public API ──

_backend: str | None = None  # "namespace", "sandbox-exec", "none"
_backend_config_mode: str | None = None  # config mode when backend was cached

#: What :func:`detect_backend` answers while a check of the host's sandbox has not answered
#: (:func:`_probe_unshare` or :func:`_probe_sandbox_exec` is ``None``). Never cached: the next
#: call asks again.
UNCHECKED = "unchecked"

#: The sentence a command is refused with while the sandbox's check has not answered.
UNCHECKED_REFUSAL = (
    "This command was not run: PersonalClaw's check of whether this computer can sandbox it did "
    "not answer in time, so it could not be run in its sandbox. Try it again."
)


#: Where Linux keeps the settings :data:`_NAMESPACES_WITHHELD_BY` names.
_PROC_SYS = Path("/proc/sys")

#: The settings that withhold unprivileged user namespaces on Linux, each with the value that
#: withholds them and the words that turn it back on.
_NAMESPACES_WITHHELD_BY = (
    (
        "kernel/apparmor_restrict_unprivileged_userns",
        "1",
        "this computer's AppArmor withholds the unprivileged user namespaces it needs "
        "(kernel.apparmor_restrict_unprivileged_userns=1): give PersonalClaw an AppArmor profile "
        "that allows them, or allow them for every program with "
        "`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`, and keep that after a "
        "restart in a file under /etc/sysctl.d",
    ),
    (
        "kernel/unprivileged_userns_clone",
        "0",
        "this computer has unprivileged user namespaces turned off "
        "(kernel.unprivileged_userns_clone=0): turn them on with "
        "`sudo sysctl -w kernel.unprivileged_userns_clone=1`, and keep that after a restart in a "
        "file under /etc/sysctl.d",
    ),
    (
        "user/max_user_namespaces",
        "0",
        "this computer allows no user namespaces (user.max_user_namespaces=0): allow them with "
        "`sudo sysctl -w user.max_user_namespaces=15000`, and keep that after a restart in a file "
        "under /etc/sysctl.d",
    ),
)


def no_sandbox_remedy() -> str:
    """What gives this computer the sandbox PersonalClaw runs commands in, as a sentence, where
    it has none (:func:`detect_backend` answers ``"none"``): on Linux, the setting that withholds
    the namespaces it needs, how to change it, and how to keep the change after a restart (a file
    under ``/etc/sysctl.d``)."""
    if sys.platform.startswith("linux"):
        for name, withholds, words in _NAMESPACES_WITHHELD_BY:
            try:
                if (_PROC_SYS / name).read_text(encoding="utf-8").strip() == withholds:
                    return f"PersonalClaw's sandbox needs Linux namespaces, and {words}."
            except OSError:
                continue
        return (
            "PersonalClaw's sandbox needs Linux's unprivileged user namespaces, and this computer "
            "withholds them: allow them, then restart PersonalClaw."
        )
    if sys.platform == "darwin":
        return (
            "PersonalClaw's sandbox on macOS is sandbox-exec (/usr/bin/sandbox-exec), which this "
            "Mac cannot start."
        )
    return "PersonalClaw's sandbox runs on Linux and macOS, and this system is neither."


def strict_refusal() -> str:
    """The sentence a command set to the strict sandbox is refused with where this computer has
    no sandbox: it is never run unconfined, as a command at the standard level is."""
    return (
        "This command was not run: it is set to run in the strict sandbox, and this computer has "
        f"no sandbox PersonalClaw can use. {no_sandbox_remedy()}"
    )


def detect_backend(config_mode: str = "auto") -> str:
    """Detect the best available sandbox backend.

    Cached after first call; cache is invalidated if *config_mode* changes. While a check has
    not answered (:func:`_probe_unshare` or :func:`_probe_sandbox_exec` is ``None``) the answer is
    :data:`UNCHECKED`, which is not cached and is never ``"none"``: a command that would be
    sandboxed is refused for that call (:data:`UNCHECKED_REFUSAL`), never run without its sandbox,
    and the next call checks again.

    *config_mode* is :func:`wrap_argv`'s ``mode``, and it is the ONLY input to this
    decision. It arrives from a per-provider option (``sandbox_mode``) or a literal at
    the call site — never from ``config.json``. This docstring used to name a config key
    under the agent section instead, which is what made that dead key look wired; the key
    was removed in #364 rather than given a meaning it never had.
    """
    global _backend, _backend_config_mode
    if _backend is not None and _backend_config_mode == config_mode:
        return _backend
    # Invalidate on config change
    if _backend_config_mode != config_mode:
        _backend = None
        _backend_config_mode = config_mode
    if config_mode == "off":
        _backend = "none"
    elif (namespaces := _probe_unshare()) is None:
        return UNCHECKED
    elif namespaces:
        _backend = "namespace"
    elif (seatbelt := _probe_sandbox_exec()) is None:
        return UNCHECKED
    elif seatbelt:
        _backend = "sandbox-exec"
    else:
        _backend = "none"
    logger.info("Sandbox backend: %s (config_mode=%s)", _backend, config_mode)
    return _backend


def reset_backend() -> None:
    """Reset cached backend (for testing or config change).

    Clears the memoised host-fact probes as well as the derived backend — otherwise
    resetting the backend would re-derive it from a frozen answer, which is not a reset.
    """
    global _backend, _backend_config_mode
    _backend = None
    _backend_config_mode = None
    _probe_unshare.cache_clear()
    _probe_unshare_net.cache_clear()
    _probe_sandbox_exec.cache_clear()


def wrap_refusal(mode: str = "auto") -> str:
    """Why a command wrapped at *mode* would be refused here, or ``""`` when it would run.

    The sentence :func:`wrap_argv` raises with, asked before anything is built, so a tool can
    refuse the call in its pre-flight: the command's run gives it no network and the sandbox
    cannot take the network away here, the desktop app cannot start the Linux namespace
    launcher (:func:`namespace_argv`) on a host whose namespaces work, the check of whether the
    namespaces work has not answered (:data:`UNCHECKED_REFUSAL`), or the command is set to the
    strict sandbox on a computer that has none (:func:`strict_refusal`)."""
    from personalclaw.net.policy import no_network_for_commands

    if (held := no_network_for_commands()) and (cannot := _cannot_take_the_network(mode)):
        return _no_network_refusal(held, cannot)
    if mode == "off":
        return ""
    from personalclaw import python_children

    backend = detect_backend(config_mode=mode)
    if backend == UNCHECKED:
        return UNCHECKED_REFUSAL
    if backend == "none" and wrap_level(mode) == "strict":
        return strict_refusal()
    if python_children.available() or backend != "namespace":
        return ""
    return python_children.refusal(NAMESPACE_REFUSAL)


def wrap_argv(argv: list[str], mode: str = "auto") -> tuple[list[str], str | None]:
    """Wrap a command a run starts with the OS-level sandbox, held to the run's egress tier.

    Args:
        argv: Original command + args.
        mode: ``"auto"``/``"standard"`` (expose .aws/.ssh/.kube),
              ``"cc"`` (hide .aws but expose .aws/config for credential_process),
              ``"strict"`` (hide everything), ``"off"`` (no sandbox).

    The run the call is made for decides whether the command keeps the network
    (``net.policy.no_network_for_commands``), read through the binding each seam that dispatches
    work for a run makes, so no launcher hands it on and none can leave it out. A command started
    for a run whose tier takes the network away is launched with none: a network namespace of
    its own on Linux, a profile that denies the network on macOS. Each such launch is an
    ``egress_launch`` row (``denied``) in the audit log. A command for a run whose tier is
    ``all``, or for no run, keeps the network. A program that is not a command of a run (an agent
    CLI's process) is wrapped by :func:`wrap_program_argv`.

    Returns:
        (wrapped_argv, cleanup_path_or_None).
        *cleanup_path* is a temp file to delete after the child exits
        (macOS seatbelt profile or Linux launcher script).
        ``None`` when no cleanup is needed.

    Raises:
        SandboxEnforcementUnavailable: the host's sandbox cannot be applied here (the desktop
            app on a Linux host, :func:`namespace_argv`), or the command's run gives it no
            network and the sandbox cannot take the network away (it is off, or this host has
            none that can), or the check of whether this host's namespaces work has not answered
            (:data:`UNCHECKED_REFUSAL`). The caller refuses the command with the message, and
            never runs it without the sandbox, or with the network its run does not give it.
    """
    from personalclaw.net.policy import no_network_for_commands

    held = no_network_for_commands()
    if held and (cannot := _cannot_take_the_network(mode)):
        raise SandboxEnforcementUnavailable(_no_network_refusal(held, cannot))
    wrapped = _wrapped(argv, mode, network=not held)
    if held:
        _record_no_network(held, argv)
    return wrapped


def wrap_program_argv(argv: list[str], mode: str = "auto") -> tuple[list[str], str | None]:
    """:func:`wrap_argv` for a program that is not a command of a run, which keeps the network.

    The sandbox providers' launch (``sandbox_providers.none``): an agent CLI's session, the agent
    a second opinion starts, the owner's terminal. An agent CLI reaches its model itself, as the
    built-in agent does, so the run it works for does not take its network away; the tools
    PersonalClaw serves it are held to that run where they ask the guard. Same paths hidden, same
    refusal where the sandbox cannot be applied.
    """
    return _wrapped(argv, mode, network=True)


def egress_bound_argv(argv: list[str], *, run: str) -> tuple[list[str], str | None]:
    """*argv* for a command that runs outside the path sandbox, held to the egress tier of *run*:
    a loop's or a workflow's check, a workflow's setup or teardown step, an effect's teardown.

    Unchanged while the run's commands keep the network. When they do not, it is launched in the
    sandbox a bash action runs in (``standard``) with its network taken away (:func:`wrap_argv`),
    and the caller removes the returned file once the command has exited (:func:`remove_wrap`).
    *run* is the identity the seam judges the command under; it holds the launch to that run
    (``net.policy.egress_held_to``), since no dispatch binds a run around these seams.

    Raises:
        SandboxEnforcementUnavailable: the run gives its commands no network and the sandbox
            cannot take the network away here, so the command is refused.
    """
    from personalclaw.net.policy import egress_held_to, no_network_for_commands

    with egress_held_to(run):
        if not no_network_for_commands():
            return list(argv), None
        return wrap_argv(argv, "standard")


def no_network_note(run: str | None = None) -> str:
    """The sentence a failed command's result ends with when it ran with its network taken away,
    or ``""`` when its run gave it the network. *run* names the run as
    :func:`egress_bound_argv` takes it; left out, the run is the one this call is made for.

    A program with no network says only that it could not connect, so its run's record says why:
    a person reading it learns the tier took the network away, not that the host is down."""
    from personalclaw.net.policy import no_network_for_commands

    held = no_network_for_commands(run)
    return f"It ran with no network access: {held}." if held else ""


def remove_wrap(cleanup: str | None) -> None:
    """Remove the file a wrap made (the cleanup path it returned) once its command has exited.
    Best-effort: a file already gone is fine."""
    if cleanup:
        try:
            os.unlink(cleanup)
        except OSError:
            pass


def wrap_level(mode: str) -> str:
    """The level a wrap at *mode* hides at (``off`` wraps nothing, :func:`_wrapped`).

    ``auto`` and ``standard`` are ``standard``, which keeps git over SSH, the AWS CLI and kubectl
    working; ``cc`` hides ``~/.aws`` but exposes ``~/.aws/config`` for credential_process flows;
    ``strict`` hides everything. The one reading of a mode's level, so what a chat's Execution
    Boundary says it hides (``dashboard.chat_boundary``) is what the wrap hides."""
    return mode if mode in ("strict", "cc") else "standard"


def _wrapped(argv: list[str], mode: str, *, network: bool) -> tuple[list[str], str | None]:
    """*argv* in the sandbox *mode* names, with or without the network (see :func:`wrap_argv`).
    Without *network* the caller has already made sure the sandbox can take it away."""
    if mode == "off":
        return argv, None

    level = wrap_level(mode)
    backend = detect_backend(config_mode=mode)

    if backend == UNCHECKED:
        raise SandboxCheckUnanswered(UNCHECKED_REFUSAL)
    if backend == "namespace":
        wrapped = namespace_argv(argv, level, network=network)
        # The launcher script is argv[1] — caller should clean it up
        return wrapped, wrapped[1]
    if backend == "sandbox-exec":
        return sandbox_exec_argv(argv, level, network=network)

    if backend == "none":
        # The strict level is never run unconfined; the standard level runs with PersonalClaw's
        # own checks only, which the chat's Execution Boundary and the Doctor say, with the remedy.
        if level == "strict":
            raise SandboxEnforcementUnavailable(strict_refusal())
        if not getattr(_wrapped, "_warned", False):
            logger.warning(
                "No OS-level sandbox available — app-level checks only. %s", no_sandbox_remedy()
            )
            _wrapped._warned = True  # type: ignore[attr-defined]
    return argv, None


def _cannot_take_the_network(mode: str) -> str:
    """Why the sandbox at *mode* cannot take a command's network away here, as a clause, or
    ``""`` when it can."""
    if mode == "off":
        return "its sandbox is set to off"
    backend = detect_backend(config_mode=mode)
    network = _probe_unshare_net() if backend == "namespace" else None
    if backend == "sandbox-exec" or network:
        return ""
    if backend == UNCHECKED or (backend == "namespace" and network is None):
        return (
            "PersonalClaw's check of whether this computer can take a command's network away did "
            "not answer in time (try it again)"
        )
    if sys.platform.startswith("linux"):
        return (
            "this machine does not let PersonalClaw give a command a network of its own (on "
            "Linux that needs unprivileged user and network namespaces)"
        )
    if sys.platform == "darwin":
        return "this Mac's sandbox-exec cannot be started"
    return "this system has no sandbox PersonalClaw can take a command's network away with"


#: How the sentence refusing a command whose network cannot be taken away opens; a surface that
#: frames the refusal in words of its own (a loop's check) takes the rest.
NOT_RUN = "This command was not run: "


def _no_network_refusal(held: str, cannot: str) -> str:
    """The sentence a command is refused with when its run gives it no network (*held*, the
    run's reason) and the sandbox cannot take the network away (*cannot*): what was not run, why,
    and which bound to change."""
    from personalclaw.net.guard import where_egress_is_narrowed

    return (
        f"{NOT_RUN}{held}, so it may run only with no network access, and {cannot}. "
        f"{where_egress_is_narrowed()}"
    )


def _record_no_network(held: str, argv: list[str]) -> None:
    """One audit row and one log line for a command launched with its network taken away: the
    run's ``egress_launch`` row (``denied``), naming the program and why. Best-effort, like every
    egress row: the network is already gone from the launch, whatever the log says."""
    from personalclaw.net.policy import run_of_this_call

    run = run_of_this_call()
    program = os.path.basename(argv[0]) if argv else ""
    logger.info("a command of %s starts with no network (%s): %s", run or "no run", program, held)
    try:
        from personalclaw.sel import sel

        sel().log_api_access(
            caller=run,
            operation="egress_launch",
            outcome="denied",
            source="net",
            resources=f"the network ({program})"[:200],
            error=held[:200],
        )
    except Exception:
        logger.debug("egress SEL audit failed", exc_info=True)


# ── Resource ceilings: post-exec delivery via the stdlib shim ──
#
# Ceilings are delivered by prepending ``python -m personalclaw._spawn_exec_shim
# <policy> -- <argv>`` to a child's command. The shim (a pure-stdlib leaf, no core
# imports) runs setrlimit in the already-exec'd, single-threaded child and then
# ``os.execv``s the real target. This is deliberately NOT ``subprocess``'s
# ``preexec_fn``: that forces CPython off ``posix_spawn``/``vfork`` onto a full
# ``fork()`` of the many-threaded gateway and runs Python before ``exec``, so a child
# can wedge on a lock another thread held at fork time while still holding every
# inherited fd (the gateway lock, the listening socket) and blocking the event loop in
# an un-awaitable ``os.read(errpipe)``. Moving delivery past ``exec`` removes that whole
# class of hazard; coverage is identical because rlimits inherit through ``exec``.

_SHIM_MODULE = "personalclaw._spawn_exec_shim"

# The four spawn profiles. A profile names WHICH ceilings apply and whether the child
# carries an OOM-killer bias,:
#   * ``tool``         — every ordinary agent-influenced spawn: the full NOFILE/NPROC/RSS
#                        ceiling + oom_score_adj=1000 (prefer killing agent work over the
#                        gateway).
#   * ``session_host`` — ACP session hosts. A host multiplexes many MCP stdio pipe pairs;
#                        a low NOFILE cap causes EMFILE crashes. So NOFILE is RAISED to the
#                        inherited hard limit, and there is NO OOM bias (a trusted host must
#                        not be the preferred kill target). NPROC/RSS still apply.
#   * ``build``        — frontend/npm builds: thousands of descriptors, so NOFILE follows
#                        the same raise-to-hard as session_host, but the OOM bias is KEPT.
#   * ``none``         — the user's own interactive terminal: no limits, no bias, no shim
#                        (the shim would have nothing to deliver and costs an interpreter
#                        startup per terminal open).
PROFILE_TOOL = "tool"
PROFILE_SESSION_HOST = "session_host"
PROFILE_BUILD = "build"
PROFILE_NONE = "none"

_PROFILES = frozenset({PROFILE_TOOL, PROFILE_SESSION_HOST, PROFILE_BUILD, PROFILE_NONE})


# ── Tier 2: cgroup v2 scopes (Linux) ──
#
# The RLIMIT shim is the enforcement FLOOR, and NOFILE is the only ceiling it delivers
# reliably. Neither of the other two is a per-process-TREE bound as an rlimit: RLIMIT_NPROC
# counts every process of the real uid (so it either denies every fork in the tree or bounds
# the tree not at all), and RLIMIT_AS bounds one address space rather than a tree's total —
# and on macOS it cannot be installed at all (measured; see ``_warn_unenforced_ceilings``).
# A cgroup v2 scope is the only mechanism that says "this spawn AND all of its descendants,
# together". It is opt-in (``sandbox.cgroup_scopes``) because it requires a systemd user
# session, and it wraps OUTSIDE the shim so the scope contains the shim and the exec'd
# target alike — a second layer above the NOFILE floor, never a replacement for it.

#: The unified (v2) hierarchy's root controller list. Its readability is the cheapest
#: positive evidence that this host is on cgroup v2 rather than v1/hybrid. Module-level so
#: tests can point it at a ``tmp_path`` file instead of monkeypatching ``open``.
_CGROUP2_CONTROLLERS = "/sys/fs/cgroup/cgroup.controllers"


def _cgroup_scopes_available() -> tuple[bool, str]:
    """Uncached body of :func:`probe_cgroup_scopes`. Returns ``(available, detail)``.

    Split out from the cached wrapper so a test can (a) simulate each platform combination
    through real filesystem/PATH/env inputs and (b) count how many times the underlying
    check actually runs. Never raises — every failure mode is a ``False`` with a reason.
    """
    try:
        if sys.platform != "linux":
            return False, f"not Linux ({sys.platform}) — cgroup scopes are a Linux-only tier"
        try:
            with open(_CGROUP2_CONTROLLERS, encoding="ascii") as fh:
                controllers = fh.read().split()
        except OSError as exc:
            return False, (
                f"no unified cgroup v2 hierarchy: {_CGROUP2_CONTROLLERS} unreadable "
                f"({exc.__class__.__name__}) — a v1/hybrid host cannot host a v2 scope"
            )
        run = shutil.which("systemd-run")
        if run is None:
            return False, "systemd-run is not on PATH — no systemd to create a scope"
        # A *live user bus* is the part that actually fails on a container or an SSH login
        # with no user manager. We test what is observable for free — the bus address env
        # var, else the well-known $XDG_RUNTIME_DIR/bus socket — rather than shelling out
        # to `systemctl --user is-system-running`: that costs a process spawn on every
        # gateway start and can BLOCK on a wedged user manager, which a probe on the spawn
        # path must never do. The trade-off is deliberate and one-directional: the env/
        # socket check can say "available" where `systemd-run` would still fail, and in
        # that case the spawn fails loudly with systemd's own diagnostic — which is the
        # correct outcome for an opt-in enforcement tier (far better than silently
        # dropping the ceiling the user asked for).
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            xdg = os.environ.get("XDG_RUNTIME_DIR") or ""
            sock = os.path.join(xdg, "bus") if xdg else ""
            if not sock or not os.path.exists(sock):
                return False, (
                    "no live systemd user bus (DBUS_SESSION_BUS_ADDRESS unset and "
                    "$XDG_RUNTIME_DIR/bus absent) — 'systemd-run --user' cannot connect"
                )
        return True, (
            "cgroup v2 + systemd user session available "
            f"({run}; root controllers: {' '.join(controllers) or 'none'})"
        )
    except Exception as exc:  # pragma: no cover - defensive; the branches above are total
        return False, f"probe error ({exc.__class__.__name__}) — treated as unavailable"


@functools.lru_cache(maxsize=1)
def probe_cgroup_scopes() -> tuple[bool, str]:
    """Return ``(available, detail)`` for the cgroup-scope tier. NEVER raises.

    "Available" means BOTH halves of what a ``systemd-run --user --scope`` needs:

    1. a **unified cgroup v2 hierarchy** — ``/sys/fs/cgroup/cgroup.controllers`` is
       readable (it exists only on v2; a v1/hybrid mount has no such file); and
    2. a **usable systemd user session** — ``systemd-run`` resolvable on ``PATH`` *and* an
       observable user bus (``DBUS_SESSION_BUS_ADDRESS``, else ``$XDG_RUNTIME_DIR/bus``).

    Cached at ``maxsize=1`` (the module's existing probe-caching idiom, cf.
    ``_ssh_supports_accept_new``) because it sits on the spawn path and the answer cannot
    change within a process' life; call ``probe_cgroup_scopes.cache_clear()`` in tests.

    Caveat recorded honestly rather than probed: a readable root controller list does not
    prove the ``pids``/``memory`` controllers are *delegated* to the user slice, so
    ``TasksMax``/``MemoryMax`` can still be inert on a host with an unusual delegation
    policy. The root controller names are included in *detail* so the doctor line shows
    what this host actually has.
    """
    available, detail = _cgroup_scopes_available()
    logger.debug("cgroup scope probe: available=%s (%s)", available, detail)
    return available, detail


class ResourceCeilings:
    """Translates the numeric ``sandbox.*`` config into a per-profile shim policy.

    A ceiling is a set of ``RLIMIT_*`` bounds plus an optional OOM bias. The same
    ``ResourceCeilings`` instance produces a different policy per profile (see the class
    docstring in this module): ``tool`` applies every configured cap with an OOM bias;
    ``session_host`` raises NOFILE to the inherited hard limit (the EMFILE fix) with no
    bias; ``build`` raises NOFILE and keeps the bias; ``none`` produces an empty policy so
    ``spawn_shim_argv`` returns the argv unwrapped.
    """

    #: The OOM-killer adjustment for biased profiles. +1000 is the max — it makes an
    #: agent child the first thing the kernel kills under memory pressure, protecting the
    #: gateway.
    OOM_BIAS = 1000

    def __init__(
        self,
        nofile: int = 4096,
        max_pids: int = 0,
        max_rss_mb: int = 0,
        cgroup_scopes: bool = False,
    ) -> None:
        # Defaults mirror SandboxConfig: NOFILE is the enforced floor; max_pids defaults to
        # 0 (OFF) because RLIMIT_NPROC is a PER-USER cap counting every process the user
        # already runs — an absolute default would break a busy host with 'cannot fork'.
        # cgroup_scopes defaults OFF: it is the opt-in second tier and needs a systemd user
        # session, so it must never be a silent requirement of a default spawn.
        self.nofile = int(nofile)
        self.max_pids = int(max_pids)
        self.max_rss_mb = int(max_rss_mb)
        self.cgroup_scopes = bool(cgroup_scopes)

    @classmethod
    def from_config(cls) -> "ResourceCeilings":
        """Build ceilings from the live ``sandbox.*`` config (0 = a disabled limit).

        Fail-open to the class defaults if the config cannot be loaded: a ceiling is a
        best-effort bound, and a broken/absent config must never BLOCK a spawn (that would
        turn a config typo into a total spawn outage). The defaults are already the safe
        floor (NOFILE only, no per-user NPROC cap)."""
        try:
            from personalclaw.config.loader import AppConfig

            sb = AppConfig.load().sandbox
            return cls(
                nofile=sb.nofile,
                max_pids=sb.max_pids,
                max_rss_mb=sb.max_rss_mb,
                cgroup_scopes=sb.cgroup_scopes,
            )
        except Exception:
            logger.debug("ResourceCeilings.from_config fell back to defaults", exc_info=True)
            return cls()

    def policy(self, profile: str) -> dict:
        """The shim policy dict for *profile*: ``{"limits": {...}, "oom_score_adj": int|None}``.

        An empty ``{}`` means "no ceiling" (the ``none`` profile, or an unknown profile
        treated as ``none`` fail-open — a spawn must never be BLOCKED by a ceiling typo).
        """
        if profile == PROFILE_NONE or profile not in _PROFILES:
            return {}
        limits: dict[str, list] = {}
        # NOFILE: tool holds both limits at the configured cap, so nothing in the child's chain
        # (an interpreter shim, a `ulimit -n`, a runtime that raises its own) can lift the soft
        # limit back to an inherited hard one; the shim still clamps to a lower inherited hard
        # limit. session_host/build raise it to the inherited hard limit (the "hard" sentinel
        # the shim resolves in-child).
        if profile in (PROFILE_SESSION_HOST, PROFILE_BUILD):
            limits["RLIMIT_NOFILE"] = ["hard", "hard"]
        elif self.nofile > 0:
            limits["RLIMIT_NOFILE"] = [self.nofile, self.nofile]
        # NPROC (fork-bomb bound) and RSS apply to every non-none profile when configured.
        if self.max_pids > 0:
            limits["RLIMIT_NPROC"] = [self.max_pids, self.max_pids]
        if self.max_rss_mb > 0:
            as_bytes = self.max_rss_mb * 1024 * 1024
            limits["RLIMIT_AS"] = [as_bytes, as_bytes]
        oom = self.OOM_BIAS if profile in (PROFILE_TOOL, PROFILE_BUILD) else None
        if not limits and oom is None:
            return {}
        return {"limits": limits, "oom_score_adj": oom}


#: Process-wide latch for the unenforced-ceiling warning. A tool-heavy turn spawns dozens of
#: children; one warning per spawn would bury the message it exists to deliver.
_UNENFORCED_CEILINGS_WARNED = False


def _warn_unenforced_ceilings(ceilings: "ResourceCeilings") -> None:
    """Warn EXACTLY ONCE per process when configured pids/RSS ceilings are not really enforced.

    Silent on two paths, both deliberate: when neither ceiling is configured (nothing is
    unenforced, so there is nothing to say), and when the cgroup-scope tier is both opted in
    and available (then pids/RSS *are* enforced, per tree).

    What macOS actually fails to enforce was MEASURED on this host (Darwin 26.6.1, CPython
    3.13), not assumed:

    * ``RLIMIT_AS`` *is* ``RLIMIT_RSS`` on Darwin (the two constants are equal) and is
      inherited as ``(RLIM_INFINITY, RLIM_INFINITY)``, yet ``setrlimit`` rejects ANY finite
      value — including a soft-only change well under the reported hard limit — with
      ``ValueError: current limit exceeds maximum limit``. The shim swallows that
      (``except (ValueError, OSError): continue``), so ``max_rss_mb`` is silently dropped:
      the ceiling is never even installed, let alone enforced.
    * ``RLIMIT_NPROC`` *does* install (hard cap 12000 inherited here) but counts every
      process of the real uid rather than this spawn's tree: under a cap of 5, the very
      FIRST ``fork()`` in the capped child failed with ``BlockingIOError(35)`` / EAGAIN
      while its own tree held one process. So the number does not mean "how many processes
      this tree may have" — below the user's existing process count it denies every fork
      (breaking legitimate tool subprocesses), above it, it bounds the tree not at all.

    Hence neither ceiling delivers "a fork bomb dies contained at ``max_pids``" on macOS.
    NOFILE, the floor, is unaffected and still applies — the warning says so, because a user
    who reads "not enforced" must not conclude the whole shim is inert.
    """
    global _UNENFORCED_CEILINGS_WARNED
    if ceilings.max_pids <= 0 and ceilings.max_rss_mb <= 0:
        return
    if _tree_ceilings_hold(ceilings):
        return
    if _UNENFORCED_CEILINGS_WARNED:
        return
    _UNENFORCED_CEILINGS_WARNED = True
    if sys.platform == "darwin":
        why = (
            "RLIMIT_AS aliases RLIMIT_RSS on Darwin and this kernel refuses to set it to any "
            "finite value, so the RSS ceiling is silently dropped; RLIMIT_NPROC counts every "
            "process of your uid, so the pids ceiling denies forks instead of sizing the tree"
        )
    else:
        why = (
            "RLIMIT_NPROC counts every process of your uid rather than this spawn's tree, and "
            "RLIMIT_AS bounds one address space rather than the tree's total; per-tree pids/"
            "RSS containment needs a cgroup v2 scope"
        )
    logger.warning(
        "sandbox ceilings NOT enforced on this platform: sandbox.max_pids=%d (pids) and "
        "sandbox.max_rss_mb=%d (RSS) do not bound this spawn's process tree — %s. A fork bomb "
        "or memory blowup in an agent child is NOT contained. sandbox.nofile=%d (NOFILE) IS "
        "still enforced by the exec shim. For real pids/RSS containment, run on Linux with "
        "cgroup v2 + a systemd user session and set sandbox.cgroup_scopes=true (probe: %s).",
        ceilings.max_pids,
        ceilings.max_rss_mb,
        why,
        ceilings.nofile,
        probe_cgroup_scopes()[1],
    )


def _tree_ceilings_hold(ceilings: "ResourceCeilings") -> bool:
    """Whether the pids and RSS ceilings bound an agent child's whole process tree here.

    Only a cgroup scope does that, and only when it is both opted in and available. One
    answer for the log warning above and for Settings › Security (:func:`child_ceilings_note`),
    so the two cannot disagree about when the ceilings hold.
    """
    return ceilings.cgroup_scopes and probe_cgroup_scopes()[0]


def child_ceilings_note(ceilings: "ResourceCeilings | None" = None) -> str:
    """What Settings › Security says about Max memory and Max processes on this host.

    ``""`` when they bound a child's whole process tree. Otherwise the sentence the
    Child process ceilings section shows above those two fields, for the same condition that
    makes :func:`_warn_unenforced_ceilings` log. The log reached only someone reading the
    gateway log, so the panel offered two limits that on a Mac do nothing a user would want.
    Said whether or not a ceiling is set, because it is what decides whether to set one.
    """
    cel = ceilings if ceilings is not None else ResourceCeilings.from_config()
    if _tree_ceilings_hold(cel):
        return ""
    if sys.platform == "darwin":
        return (
            "On this Mac, Max memory is never applied, because macOS refuses a memory limit on "
            "a child process, and Max processes counts every process you run rather than the "
            "child's. Neither contains a runaway child. Max open files is enforced."
        )
    if not sys.platform.startswith("linux"):
        return "PersonalClaw applies none of these ceilings on this platform."
    available, detail = probe_cgroup_scopes()
    how = (
        "Turn on Cgroup scopes below to bound the whole tree."
        if available
        else "Bounding the whole tree needs cgroup scopes, which this machine can't run "
        f"({detail})."
    )
    return (
        "Here, Max memory bounds each process of a child on its own, and Max processes counts "
        "every process you run, so neither contains a child's whole process tree. "
        f"{how} Max open files is enforced."
    )


#: Where ``sandbox.nofile`` is changed, in the words Settings shows.
OPEN_FILE_LIMIT_SETTING = "Settings › Security › Child process ceilings › Max open files"
#: The audit row a child that ran out of open files leaves; the Doctor counts them over a day.
OPEN_FILE_LIMIT_OPERATION = "child.open_file_limit"
#: How a child says it ran out of open files: the C library's words, errno's name, Python's.
#: "…in system" is the whole machine's table (ENFILE), which no ceiling here sets.
_OUT_OF_FILES = re.compile(
    r"too many open files(?! in system)|\bEMFILE\b|\[Errno 24\]", re.IGNORECASE
)


def _ran_out_of_files_at(output: str, ceilings: "ResourceCeilings | None") -> int:
    """The open-file ceiling a failed child's *output* says it ran out at, or 0."""
    if not output or not _OUT_OF_FILES.search(output):
        return 0
    cel = ceilings if ceilings is not None else ResourceCeilings.from_config()
    return max(cel.nofile, 0)


def _record_open_file_limit(child: str, limit: int) -> None:
    """The audit row of one child that ran out of open files at *limit*; best-effort."""
    try:
        from personalclaw.sel import sel

        sel().log_api_access(
            caller=child[:80],
            operation=OPEN_FILE_LIMIT_OPERATION,
            outcome="failed",
            source="sandbox",
            resources=child[:200],
            metadata={"limit": limit},
        )
    except Exception:  # noqa: BLE001 — the sentence still reaches the error without its row
        logger.debug("open-file-limit audit row failed", exc_info=True)


def open_file_limit_words(
    output: str, *, child: str, ceilings: "ResourceCeilings | None" = None
) -> str:
    """The sentence a failed tool child's error ends with when it ran out of open files, or "".

    A tool child holds both open-file limits at ``sandbox.nofile``, so one that needs more fails
    with EMFILE, and its own words never say where that limit is set. A caller passes the
    failed child's output; when it says EMFILE and the ceiling is on, this hands one audit row
    (what *child* is, and the limit) to the log's own thread for the Doctor, never waiting on the
    disk, so async code calls it as it is, and returns where to raise the limit. Never call it
    for a child that succeeded: output can quote the words without having run out.
    """
    limit = _ran_out_of_files_at(output, ceilings)
    if not limit:
        return ""
    try:
        from personalclaw.sel import sel_log_soon

        sel_log_soon(_record_open_file_limit, child, limit)
    except Exception:  # noqa: BLE001 — the sentence still reaches the error without its row
        logger.debug("open-file-limit audit row not handed off", exc_info=True)
    return (
        f"It ran out of open files at the limit of {limit}: raise {OPEN_FILE_LIMIT_SETTING} "
        "if it needs more."
    )


def cgroup_scope_argv(argv: list[str], ceilings: "ResourceCeilings") -> list[str]:
    """Wrap *argv* in a ``systemd-run --user --scope``, or return it UNCHANGED.

    Unchanged on every opted-out or unenforceable path — the tier is additive, so a host
    that cannot host a scope keeps exactly the behaviour it had before this tier existed:

    * ``ceilings.cgroup_scopes`` is False (the default — not opted in);
    * neither ``max_pids`` nor ``max_rss_mb`` is configured (a scope with no properties
      would cost a systemd round-trip per spawn and enforce nothing);
    * :func:`probe_cgroup_scopes` says the host has no v2 hierarchy / user session.

    A property is emitted only when its ceiling is configured (``> 0``): ``TasksMax=0``
    would be an accidental *total* denial rather than a disabled limit. ``MemorySwapMax=0``
    always accompanies ``MemoryMax`` — without it the tree can escape the memory cap into
    swap, which is exactly the blowup ``MemoryMax`` is there to stop.
    """
    if not argv:
        return argv
    if not ceilings.cgroup_scopes:
        return list(argv)
    if ceilings.max_pids <= 0 and ceilings.max_rss_mb <= 0:
        return list(argv)
    available, _detail = probe_cgroup_scopes()
    if not available:
        return list(argv)
    props: list[str] = []
    if ceilings.max_pids > 0:
        props.append(f"--property=TasksMax={ceilings.max_pids}")
    if ceilings.max_rss_mb > 0:
        props.append(f"--property=MemoryMax={ceilings.max_rss_mb}M")
        props.append("--property=MemorySwapMax=0")
    return ["systemd-run", "--user", "--scope", "--quiet", *props, "--", *argv]


def spawn_shim_argv(
    argv: list[str],
    profile: str = PROFILE_TOOL,
    ceilings: "ResourceCeilings | None" = None,
) -> list[str]:
    """Return *argv* prefixed with the ceiling-shim invocation for *profile*.

    ``none`` (or an empty policy) returns *argv* unchanged — no shim, no interpreter
    startup cost. Otherwise the result is
    ``[sys.executable, "-P", "-m", _SHIM_MODULE, <policy-json>, "--", *argv]``
    (``self_update.python_child_argv``); the shim applies the limits in the exec'd child and
    ``execv``s ``argv``. ``-P`` keeps the working folder, the agent's own, off the shim's import
    path, so a ``personalclaw`` package there is never what runs ahead of the sandbox.

    When the cgroup-scope tier is opted in and available, that shim invocation is itself
    wrapped in a ``systemd-run --user --scope`` (see :func:`cgroup_scope_argv`) so the scope
    contains the shim *and* the exec'd target: a second enforcement layer ABOVE the NOFILE
    floor, never a substitute for it. Composing it here — the single point every
    agent-influenced spawn already funnels through, including
    :func:`create_subprocess_limited` — keeps the tier from needing a second call site.
    """
    if not argv:
        return argv
    cel = ceilings if ceilings is not None else ResourceCeilings.from_config()
    policy = cel.policy(profile)
    if not policy:
        return list(argv)
    _warn_unenforced_ceilings(cel)
    from personalclaw.self_update import python_child_argv

    shimmed = python_child_argv(
        _SHIM_MODULE, json.dumps(policy, separators=(",", ":")), "--", *argv
    )
    return cgroup_scope_argv(shimmed, cel)


async def create_subprocess_limited(
    *argv: str,
    profile: str = PROFILE_TOOL,
    ceilings: "ResourceCeilings | None" = None,
    **kwargs: object,
):
    """``asyncio.create_subprocess_exec`` with the ceiling shim prepended.

    This is the async seam every agent-influenced spawn goes through instead of a raw
    ``create_subprocess_exec``. It NEVER passes ``preexec_fn`` (that is the whole point):
    the ceiling is delivered by the shim after ``exec``, so the parent stays on
    ``posix_spawn`` and the event loop never blocks on a forked child. Extra kwargs
    (``stdout``, ``env``, ``cwd``, ``start_new_session`` …) pass straight through.
    """
    import asyncio

    wrapped = spawn_shim_argv(list(argv), profile, ceilings)
    return await asyncio.create_subprocess_exec(*wrapped, **kwargs)  # type: ignore[arg-type]
