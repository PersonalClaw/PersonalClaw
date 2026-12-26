"""The parts of the OS sandbox that take nothing from PersonalClaw: the folders, files and
variables each level hides, the environment names a child is passed, the Linux namespace
launcher's text, and the sockets the launcher holds a command from.

``sandbox._build_launcher_script`` fills :data:`_LAUNCHER` in for each launch (``str.format``),
with :data:`_LAUNCHER_HELPERS` as its ``helpers``. :mod:`personalclaw.sandbox` imports back each
name it uses here.
"""

import os
import re
from pathlib import Path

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
        # A wrapped launch's own folder of the security log's spool (`owner_only`): a name, not a
        # path, and the fence refuses a launch any folder but its own whatever it says.
        "PERSONALCLAW_SEL_SPOOL",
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


#: The launcher's helpers that take no value from ``sandbox._build_launcher_script``, kept out
#: of :data:`_LAUNCHER`'s fields: the scratch folder the bind sources come from, the flags a
#: read-only remount keeps, and the security log's fence (``owner_only.AUDIT_FENCED``).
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
                continue  # the home's own filesystem, not a tmpfs of its own
            _remove_stale_scratch(candidate)
            return tempfile.mkdtemp(dir=candidate, prefix=prefix)
        except (OSError, ValueError):
            continue
    # No tmpfs: the system default tempdir (typically /tmp).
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


def _fence_audit_home(libc, home):
    """Fence a home that is not the one in use (the owner's default home, beside a dev or a test
    one): *home* bound onto itself and made read-only, with nothing in it bound back writable, as
    a sandbox writes in the home in use alone (``sandbox_writes``). Its log and archive then
    cannot be changed, no key can be made or replaced in it, and as a mount point it cannot be
    moved aside. A home that cannot be fenced stops the command."""
    if not os.path.isdir(home) or os.path.islink(home):
        return
    h = home.encode()
    if libc.mount(h, h, None, _MS_BIND | _MS_REC, None) != 0:
        sys.exit(f"sandbox: could not fence the security log: errno {ctypes.get_errno()}")
    readonly = _MS_BIND | _MS_REMOUNT | _MS_RDONLY | _kept_flags(home)
    if libc.mount(None, h, None, readonly, None) != 0:
        sys.exit(f"sandbox: could not fence the security log: errno {ctypes.get_errno()}")


def _hide(libc, scratch, path, *, folder):
    """Bind an empty read-only folder of this launch's over the folder *path*, or an empty file
    over any other entry, so the command reads nothing there. One that cannot be hidden stops the
    command."""
    if folder:
        source = tempfile.mkdtemp(dir=scratch)
    else:
        fd, source = tempfile.mkstemp(dir=scratch)
        os.close(fd)
    p = path.encode()
    readonly = _MS_BIND | _MS_REMOUNT | _MS_RDONLY
    if (
        libc.mount(source.encode(), p, None, _MS_BIND, None) != 0
        or libc.mount(None, p, None, readonly | _kept_flags(path), None) != 0
    ):
        sys.exit(f"sandbox: could not hide {path!r}: errno {ctypes.get_errno()}")


def _hide_unadmitted(libc, scratch, home, admitted, done):
    """Hide each entry at the top of *home* a sandbox is not shown (*admitted*, which is
    ``sandbox.home_view_admits``, the list macOS shows too), but the names in *done*, which are
    fenced apart. A link is left as it is: a bind follows it, and what it names is held where
    that is. A folder hidden here hides what is made in it later too."""
    for name in sorted(os.listdir(home)):
        if name in admitted or name in done:
            continue
        path = os.path.join(home, name)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISLNK(st.st_mode):
            _hide(libc, scratch, path, folder=stat.S_ISDIR(st.st_mode))


def _show_own_spool(libc, scratch, home, name, launch):
    """Show the command nothing of *home*'s security-log spool (*name*) but *launch*'s own folder
    in it, writable: an empty read-only folder of this launch's over the spool, with the launch's
    folder bound into it first (from the spool as it is before the hide). A bind is as read-only as
    the mount it is from, and the home is read-only by now, so that one is remounted without the
    flag. A spool that cannot be fenced stops the command."""
    spool = os.path.join(home, name)
    if not os.path.isdir(spool) or os.path.islink(spool):
        return
    view = tempfile.mkdtemp(dir=scratch)
    own = os.path.join(spool, launch) if launch else ""
    if own and os.path.isdir(own) and not os.path.islink(own):
        inside = os.path.join(view, launch)
        os.mkdir(inside, 0o700)
        i = inside.encode()
        writable = _MS_BIND | _MS_REMOUNT | _kept_flags(own)
        if (
            libc.mount(own.encode(), i, None, _MS_BIND, None) != 0
            or libc.mount(None, i, None, writable, None) != 0
        ):
            sys.exit(f"sandbox: could not fence the spool: errno {ctypes.get_errno()}")
    s = spool.encode()
    readonly = _MS_BIND | _MS_REMOUNT | _MS_RDONLY
    if (
        libc.mount(view.encode(), s, None, _MS_BIND | _MS_REC, None) != 0
        or libc.mount(None, s, None, readonly | _kept_flags(spool), None) != 0
    ):
        sys.exit(f"sandbox: could not fence the spool: errno {ctypes.get_errno()}")


def _show_files_alone(libc, scratch, home, files):
    """Show the command, of each folder at the top of *home* that holds one of *files*
    (home-relative, ``sandbox.home_view_files_in_use``), those files alone, each written where it
    is: an empty read-only folder of this launch's over the folder, each file bound into it first.
    The folder is the entry a walk that follows no link opens (``_open_no_links``), and a file not
    there is made in it, as the tool server would make the lock it opens. A file is bound by the
    entry the same walk opens, a regular file with one name alone; any other is not shown. The
    names of the folders fenced so, which the hide of the others leaves; a folder that cannot be
    fenced stops the command."""
    alone = {}
    for file in files:
        top, _, name = file.partition(os.sep)
        if top and name and os.sep not in name:
            alone.setdefault(top, []).append(name)
    made = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fenced = []
    for top, names in sorted(alone.items()):
        folder = os.path.join(os.path.realpath(home), top)
        held = _open_no_links(folder)
        if held is None:
            continue
        try:
            if not stat.S_ISDIR(os.fstat(held).st_mode):
                continue
            for name in names:
                try:
                    os.close(os.open(name, made, 0o600, dir_fd=held))
                except OSError:
                    pass
        finally:
            os.close(held)
        view = tempfile.mkdtemp(dir=scratch)
        for name in names:
            held = _open_no_links(os.path.join(folder, name))
            if held is None:
                continue
            try:
                st = os.fstat(held)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    continue
                inside = os.path.join(view, name)
                os.close(os.open(inside, made, 0o600))
                p = f"/proc/self/fd/{held}".encode()
                if libc.mount(p, inside.encode(), None, _MS_BIND, None) != 0:
                    sys.exit(f"sandbox: could not fence {folder!r}: errno {ctypes.get_errno()}")
            finally:
                os.close(held)
        f = folder.encode()
        readonly = _MS_BIND | _MS_REMOUNT | _MS_RDONLY
        if (
            libc.mount(view.encode(), f, None, _MS_BIND | _MS_REC, None) != 0
            or libc.mount(None, f, None, readonly | _kept_flags(folder), None) != 0
        ):
            sys.exit(f"sandbox: could not fence {folder!r}: errno {ctypes.get_errno()}")
        fenced.append(top)
    return fenced


def _under(path, folder):
    """Whether *path* is *folder* or in it."""
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _one_of_ours(info):
    """Whether *info* (a stat) is a regular file of this user's with one link."""
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == REAL_UID


def _may_carry(path):
    """The device and inode of *path* when the launch may carry it, else ``None``: an absolute
    path with no link in it, to a regular file of this user's with one link."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if os.path.isabs(path) and os.path.realpath(path) == path and _one_of_ours(info):
        return info.st_dev, info.st_ino
    return None


#: Opens a name as a handle on the entry it is, read from nothing and followed nowhere (Linux's
#: O_PATH). 0 where there is none: the launcher is also driven, its syscalls stood in for, on
#: hosts without it, where the walk below opens each name to read instead.
_O_PATH = getattr(os, "O_PATH", 0)


def _open_no_links(path):
    """A descriptor on the entry at *path*, an absolute path, opened one name at a time from the
    root, each name opened in the folder the one before it opened (``dir_fd``) and none followed
    if it is a link: each name but the last as a folder, the last as a handle (O_PATH) on whatever
    it is, a link included, so the caller reads from the descriptor what it is. ``None``, and no
    descriptor left open, when a name is empty, ``.`` or ``..``, a name but the last is a link or
    not a folder, or a name is not there."""
    names = path.split(os.sep)[1:]
    if not os.path.isabs(path) or any(name in ("", ".", "..") for name in names):
        return None
    folder = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(os.sep, _O_PATH | folder)
    except OSError:
        return None
    for i, name in enumerate(names):
        flags = _O_PATH | (folder if i < len(names) - 1 else os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            opened = os.open(name, flags, dir_fd=fd)
        except OSError:
            return None
        finally:
            os.close(fd)
        fd = opened
    return fd


def _copy_in(held, real, path, seen):
    """Copy the carried file at *path* from the real folder *real*, read through the descriptor
    *held* on it and never through a link, to *path* in the command's own folder, made new with
    its mode. One that is no longer a file the launch may carry once open, or is not the file the
    check saw (*seen*, its device and inode), stops the command, and nothing is copied."""
    source = os.path.join(f"/proc/self/fd/{held}", os.path.relpath(path, real))
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        info = os.fstat(src.fileno())
        if not _one_of_ours(info):
            sys.exit(f"sandbox: could not carry {path!r}: not a file of this user's")
        if (info.st_dev, info.st_ino) != seen:
            sys.exit(f"sandbox: could not carry {path!r}: not the file the launch checked")
        os.makedirs(os.path.dirname(path), 0o700, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(path, flags, stat.S_IMODE(info.st_mode)), "wb") as dst:
            shutil.copyfileobj(src, dst)


def _private_tmp(libc, scratch, tmp, backing, carried, carry):
    """Give the command a *tmp* of its own: an empty folder made in *backing*, mode 1777, bound
    over it, with each path in *carried* that is in it and there (the command's folder, the
    homes, the launch's scratch, the run's own temporary folder) bound back from the real one.
    The folders above a path bound back are made empty in it. Each file in *carry* that is in it,
    outside those paths, is copied to the same path in the command's own (:func:`_copy_in`), and
    no other file of the real one is. The real *tmp* is bound to a folder of this launch's first,
    the paths are bound back and the files copied from that through a descriptor once *tmp* is
    covered, and it is detached after where its path is in view. The command does not run when
    *backing* is not a folder, when a file in *carry* is not one the launch may carry
    (:func:`_may_carry`), or when a path cannot be kept or a file carried."""
    if not backing or not os.path.isdir(backing) or os.path.islink(backing):
        sys.exit(f"sandbox: no folder to give the command its own {tmp!r} in")
    seen = {}
    for path in carry:
        seen[path] = _may_carry(path)
        if seen[path] is None:
            sys.exit(f"sandbox: could not carry {path!r}: not a file of this user's")
    real = os.path.realpath(tmp)
    paths = sorted({os.path.realpath(p) for p in carried if p})
    inside = [p for p in paths if p != real and _under(p, real)]
    kept = [p for p in inside if not any(q != p and _under(p, q) for q in inside)]
    folders = {p: os.path.isdir(p) for p in kept if os.path.lexists(p)}
    copies = [p for p in carry if _under(p, real) and not any(_under(p, k) for k in kept)]
    staging = tempfile.mkdtemp(dir=scratch)
    fresh = tempfile.mkdtemp(dir=backing)
    os.chmod(fresh, 0o1777)
    if libc.mount(real.encode(), staging.encode(), None, _MS_BIND | _MS_REC, None) != 0:
        sys.exit(f"sandbox: could not hold {real!r}: errno {ctypes.get_errno()}")
    held = os.open(staging, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if libc.mount(fresh.encode(), real.encode(), None, _MS_BIND, None) != 0:
            sys.exit(f"sandbox: could not cover {real!r}: errno {ctypes.get_errno()}")
        for path in folders:
            if folders[path]:
                os.makedirs(path, 0o700, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(path), 0o700, exist_ok=True)
                if not os.path.lexists(path):
                    os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
            source = os.path.join(f"/proc/self/fd/{held}", os.path.relpath(path, real))
            if libc.mount(source.encode(), path.encode(), None, _MS_BIND | _MS_REC, None) != 0:
                sys.exit(f"sandbox: could not keep {path!r}: errno {ctypes.get_errno()}")
        for path in copies:
            try:
                _copy_in(held, real, path, seen[path])
            except OSError as exc:
                sys.exit(f"sandbox: could not carry {path!r}: {exc.strerror or exc}")
    finally:
        os.close(held)
    if not _under(os.path.realpath(scratch), real):
        if libc.umount2(staging.encode(), _MNT_DETACH) != 0:
            sys.exit(f"sandbox: could not let go of {real!r}: errno {ctypes.get_errno()}")
    own = os.environ.get("TMPDIR") or ""
    if own and _under(os.path.realpath(own), real) and not os.path.isdir(own):
        os.makedirs(own, 0o700, exist_ok=True)


def _shut_to_us(path):
    """Whether *path* is under a folder this user can neither enter nor open to itself: one of
    another user's, with no way in for this one (rootful Podman's ``/run/podman``). The command
    is this user too, so nothing in it reaches *path*. A folder of this user's own is not one:
    the command could change its mode. A link is asked about where it leads, as the bind follows
    it (``/run/docker.sock`` leads into ``/run/podman`` where Podman stands in for Docker)."""
    folder = os.path.dirname(os.path.realpath(path))
    while True:
        try:
            owner = os.stat(folder).st_uid
        except PermissionError:
            folder = os.path.dirname(folder)
        except OSError:
            return False
        else:
            return owner != os.getuid() and not os.access(folder, os.X_OK)


def _hide_if_there(libc, scratch, path, *, folder):
    """:func:`_hide`, for a *path* that may not be there, found by the bind itself and never
    looked at first: one that is not there is left, as is one the bind cannot get to that is out
    of the command's reach (:func:`_shut_to_us`), and any other that cannot be hidden stops the
    command. The remount keeps the flags of the launch's own folder, which the bind is."""
    if folder:
        source = tempfile.mkdtemp(dir=scratch)
    else:
        fd, source = tempfile.mkstemp(dir=scratch)
        os.close(fd)
    p = path.encode()
    if libc.mount(source.encode(), p, None, _MS_BIND, None) != 0:
        err = ctypes.get_errno()
        if err in (errno.ENOENT, errno.ENOTDIR) or err == errno.EACCES and _shut_to_us(path):
            return
        sys.exit(f"sandbox: could not hide {path!r}: errno {err}")
    readonly = _MS_BIND | _MS_REMOUNT | _MS_RDONLY | _kept_flags(source)
    if libc.mount(None, p, None, readonly, None) != 0:
        sys.exit(f"sandbox: could not hide {path!r}: errno {ctypes.get_errno()}")


def _own_runtime(libc, scratch, folders):
    """Bind an empty folder of this launch's, 0700 and writable, over each of the user's runtime
    *folders* that is there, found by the bind itself: the command reaches no socket another
    program keeps there (the session bus, Wayland, the key agents, Podman) and keeps its own
    runtime files in the launch's folder. It comes after every bind whose source is the launch's
    scratch, which may be in one: so each folder of the launch's is made first and bound through a
    descriptor, and one spelled two ways (WSL2 has ended ``$XDG_RUNTIME_DIR`` in a slash) is one.
    One out of the command's reach (:func:`_shut_to_us`) is left; any other that is there but
    cannot be covered stops the command."""
    covers = {}
    for folder in map(os.path.realpath, folders):
        if folder not in covers:
            own = tempfile.mkdtemp(dir=scratch)
            covers[folder] = os.open(own, os.O_RDONLY | os.O_DIRECTORY)
    for folder, own in covers.items():
        failed = libc.mount(f"/proc/self/fd/{own}".encode(), folder.encode(), None, _MS_BIND, None)
        err = ctypes.get_errno()
        os.close(own)
        if failed:
            if err in (errno.ENOENT, errno.ENOTDIR) or err == errno.EACCES and _shut_to_us(folder):
                continue
            sys.exit(f"sandbox: could not cover {folder!r}: errno {err}")
'''


_DAEMON_SOCKETS = ("/var/run/docker.sock", "/run/docker.sock", "/run/podman/podman.sock")
_SOCKET_HOME_FOLDERS = (".colima", ".lima", ".docker", ".gnupg")


def _linux_socket_holds() -> list:
    """What the Linux launcher holds so a command reaches no other program's socket, as JSON's
    ``[tmp, runtime folders, daemon sockets, home folders]``: ``/tmp``, which the command gets an
    empty one of its own over, with its own paths kept (the launcher's ``_private_tmp``); the
    user's runtime folders (``$XDG_RUNTIME_DIR`` as given, and ``/run/user/<uid>``), which an
    empty folder of the launch's covers last of all the binds; and the daemons' sockets
    (Docker's, at both spellings of its folder, and rootful Podman's) and the folders under the
    user's home where a container machine or a key agent keeps its sockets (Colima's, Lima's,
    Docker's and GnuPG's), each hidden where it is there. Paths only: nothing here is looked at,
    and the launcher's binds find each one themselves."""
    home = str(Path.home())
    runtime = [os.environ.get("XDG_RUNTIME_DIR") or "", f"/run/user/{os.getuid()}"]
    return [
        "/tmp",
        [folder for folder in dict.fromkeys(runtime) if folder],
        list(_DAEMON_SOCKETS),
        [os.path.join(home, name) for name in _SOCKET_HOME_FOLDERS],
    ]


#: The launcher: a field for each value ``sandbox._build_launcher_script`` reads for a launch,
#: and ``helpers`` for :data:`_LAUNCHER_HELPERS`.
_LAUNCHER = '''#!/usr/bin/env python3
"""Namespace sandbox launcher — spawned by PersonalClaw."""
import ctypes
import ctypes.util
import errno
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
_MNT_DETACH    = 2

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
NO_NETWORK = {no_network}
AUDIT_HOMES, AUDIT_KEY, AUDIT_NAMES, AUDIT_PATTERNS = {audit_json}
HOME_ADMITS, HOME_READ_ONLY, HELD_FOLDERS, SPOOL_NAME, SPOOL_LAUNCH, IN_USE_FILES = {view_json}
HOME_WRITES, HIDDEN_FILES, STATE_FOLDERS = {writes_json}
PRIVATE_TMP, RUNTIME_FOLDERS, DAEMON_SOCKETS, SOCKET_FOLDERS = {sockets_json}
RUN_SCRATCHES = {run_scratches_json}
TMP_BACKING = {backing_json}
CARRY = {carry_json}

# The tmpfs the empty bind sources come from, first usable one wins.
RUNTIME_DIRS = [f"/run/user/{{REAL_UID}}", "/dev/shm"]
# Each launch keeps its bind sources in one folder of its own, named for the launcher's pid,
# and removes it when its command exits. A launcher that was killed (a timeout signals the
# whole group) cannot, so each launch first removes the folders of launchers that are gone.
SCRATCH_PREFIX = "personalclaw_sb_"


def _load_libc():
    """The three syscalls the child needs. Loaded when a launch runs, not at import: ``unshare``
    is Linux-only, and the launcher is also loaded to be driven with them stood in for."""
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    libc.mount.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
        ctypes.c_ulong, ctypes.c_void_p,
    ]
    libc.mount.restype = ctypes.c_int
    libc.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]
    libc.umount2.restype = ctypes.c_int
    libc.unshare.argtypes = [ctypes.c_int]
    libc.unshare.restype = ctypes.c_int
    return libc


{helpers}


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
        collected = []

        def _forward(signum, _frame):
            # A stop meant for the command reaches it, and the parent lives to clean up.
            caught.append(signum)
            if collected:
                return  # the command is gone, and its pid may be another program's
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
            collected.append(pid)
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
        cwd = os.getcwd()
        if PRIVATE_TMP:
            own = os.path.realpath(os.environ.get("TMPDIR") or os.sep)
            run = [own] if os.path.dirname(own) == RUN_SCRATCHES else []
            kept = [cwd, OWNER_HOME, *AUDIT_HOMES, scratch, *run]
            _private_tmp(libc, scratch, PRIVATE_TMP, TMP_BACKING, kept, CARRY)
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
                if libc.mount(per_dir_empty, target, None, _MS_BIND, None) != 0:
                    sys.exit(f"sandbox: could not hide {{d!r}}: errno {{ctypes.get_errno()}}")

        # Restore selectively exposed files into the now-empty mounts
        for src_path, filename in EXPOSE_FILES:
            if src_path in expose_data:
                parent = os.path.dirname(src_path)
                dest = os.path.join(parent, filename)
                with open(dest, "wb") as fh:
                    fh.write(expose_data[src_path])
                os.chmod(dest, 0o444)

        # Bind-mount empty files over individual sensitive files. The empty file comes from
        # this launch's scratch.
        for f in SENSITIVE_FILES:
            target = f.encode()
            if os.path.isfile(target):
                fd, empty_path = tempfile.mkstemp(dir=scratch)
                os.close(fd)
                if libc.mount(empty_path.encode(), target, None, _MS_BIND, None) != 0:
                    sys.exit(f"sandbox: could not hide {{f!r}}: errno {{ctypes.get_errno()}}")

        # .ssh: hide keys but expose known_hosts content (strict only)
        if HIDE_SSH and os.path.isdir(SSH_DIR):
            kh_data = b""
            if os.path.isfile(SSH_KNOWN_HOSTS):
                with open(SSH_KNOWN_HOSTS, "rb") as fh:
                    kh_data = fh.read()
            ssh_tmp = tempfile.mkdtemp(dir=scratch).encode()
            if libc.mount(ssh_tmp, SSH_DIR.encode(), None, _MS_BIND, None) != 0:
                sys.exit(f"sandbox: could not hide {{SSH_DIR!r}}: errno {{ctypes.get_errno()}}")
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
        # read-only, and only the places a sandbox writes in (`sandbox_writes`) that are there
        # are bound back writable first. Every other file or folder is then refused whether it
        # exists or not, and however often it is replaced; what the shell cannot do is add,
        # remove or rename an entry at the top of the home, which is PersonalClaw's own to lay out.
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
            for path in HOME_WRITES:
                try:
                    st = os.lstat(path)
                except OSError:
                    continue
                # A link is left as it is: a bind follows it, so binding a link to an owner-only
                # path would open that path. A hard link to an owner-only file is the same file.
                if os.path.realpath(path) != path:
                    continue
                if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
                    continue
                if (st.st_dev, st.st_ino) in fenced:
                    continue
                # Each entry is bound by its descriptor. It is opened one name at a time, with no
                # link followed (`_open_no_links`), and held to the entry seen above: the same
                # device and inode, a folder or a file, and none of the fenced ones. Then the
                # descriptor is bound onto itself. If the open or that check fails, the command
                # stops.
                held = _open_no_links(path)
                if held is None:
                    sys.exit(f"sandbox: {{path}} changed while the home was fenced")
                try:
                    now = os.fstat(held)
                    if (
                        (now.st_dev, now.st_ino) != (st.st_dev, st.st_ino)
                        or not (stat.S_ISDIR(now.st_mode) or stat.S_ISREG(now.st_mode))
                        or (now.st_dev, now.st_ino) in fenced
                    ):
                        sys.exit(f"sandbox: {{path}} changed while the home was fenced")
                    p = f"/proc/self/fd/{{held}}".encode()
                    libc.mount(p, p, None, _MS_BIND | _MS_REC, None)
                finally:
                    os.close(held)
            readonly = _MS_BIND | _MS_REMOUNT | _MS_RDONLY | _kept_flags(OWNER_HOME)
            if libc.mount(None, h, None, readonly, None) != 0:
                sys.exit(f"sandbox: could not fence the home: errno {{ctypes.get_errno()}}")
        for home in AUDIT_HOMES:
            if home != OWNER_HOME:
                _fence_audit_home(libc, home)

        # The home a sandbox is shown (`sandbox.home_view_admits`, the one list macOS shows too):
        # every other entry at the top of each home is hidden by name, but a link, and each held
        # folder that holds a copy of one, wherever it is (inside an entry a home admits too). The
        # held folders were made before launch (`sandbox._held_home_folders`), so each hide has
        # its folder to hold. Of the security log's spool the launch is shown its own folder alone,
        # and of each folder that holds a file `sandbox.home_view_files_in_use` names, the home in
        # use alone shows those files alone (`_show_files_alone`).
        for home in AUDIT_HOMES:
            if os.path.isdir(home) and not os.path.islink(home):
                launch = SPOOL_LAUNCH if home == OWNER_HOME else ""
                files = IN_USE_FILES if home == OWNER_HOME else []
                _show_own_spool(libc, scratch, home, SPOOL_NAME, launch)
                apart = _show_files_alone(libc, scratch, home, files)
                # The folder the CLI keeps its own state in, bound writable above, is shown to
                # its launch alone, in the home in use (`sandbox_writes.keeping`).
                state = [os.path.basename(f) for f in STATE_FOLDERS if os.path.dirname(f) == home]
                done = (AUDIT_KEY, SPOOL_NAME, *apart, *state)
                _hide_unadmitted(libc, scratch, home, HOME_ADMITS, done)
        for path in HIDDEN_FILES:
            _hide(libc, scratch, path, folder=False)
        for folder in HELD_FOLDERS:
            if os.path.isdir(folder) and not os.path.islink(folder):
                _hide(libc, scratch, folder, folder=True)
        for folder in SOCKET_FOLDERS:
            _hide_if_there(libc, scratch, folder, folder=True)
        for daemon in DAEMON_SOCKETS:
            _hide_if_there(libc, scratch, daemon, folder=False)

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

        # This folder says who may sign in to this computer and with what (`owner_only.SSH_FOLDER`).
        # Where it is there it is held as the memory folders are, at every level: bound onto itself
        # read-only, so nothing in it is written, added or removed from in here, and as a mount
        # point it stays where it is. What is read of it is unchanged. A link is held at the folder
        # it leads to. One that is missing is not made here: a name that is not there cannot be
        # held, and the screen holds it. One that cannot be held stops the command.
        if os.path.isdir(SSH_DIR):
            real = os.path.realpath(SSH_DIR)
            r = real.encode()
            if (
                libc.mount(r, r, None, _MS_BIND | _MS_REC, None) != 0
                or libc.mount(
                    None, r, None, _MS_BIND | _MS_REMOUNT | _MS_RDONLY | _kept_flags(real), None
                )
                != 0
            ):
                sys.exit(f"sandbox: could not hold {{SSH_DIR!r}}: errno {{ctypes.get_errno()}}")

        _own_runtime(libc, scratch, RUNTIME_FOLDERS)
        try:
            os.chdir(cwd)
        except OSError as exc:
            sys.exit(f"sandbox: could not enter {{cwd!r}}: {{exc.strerror or exc}}")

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
