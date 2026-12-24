"""What an agent may not write: what runs as the owner, and what they allowed.

**In PersonalClaw's home** (:data:`HOME`):

* ``config.json`` — among much else, the agent CLI's own hooks (``agent.agent_hooks``) and where
  they are imported from (``agent.agent_hooks_dir``).
* ``mcp.json`` — the MCP servers PersonalClaw starts, each a command it runs as the owner. A
  server runs only once the owner allowed what it runs (``mcp_grants``), so a definition written
  here runs nothing on its own; the fence keeps the agent from changing or removing the owner's.
* ``hooks/`` — the scripts those hooks import (``agent._autoimport_agent_hooks``).
* ``agents/`` — the agent CLI's config, into which those hooks are merged (``agent.py``), and
  every agent definition.
* ``grants/`` — the owner's yes to what an agent wrote (``owner_grants``).

**The security log's own entries** (:data:`AUDIT_FENCED`), in the home in use and the default
one: the key that signs its rows, which the fence keeps unread as well as unwritten, and the log
and its archive. The fence alone holds these (``sandbox``); the screens refuse the key by name as
the reading rules' (``security.OWN_SECRET_BASENAMES``).

**Git's own settings and hook scripts** (:data:`GIT`), which the owner's git reads, and runs what
they name, whenever she uses a repository, outside any sandbox:

* a repository's settings: ``config`` in its git folder, a linked worktree's ``config.worktree``,
  and ``commondir``, which says where a linked worktree's settings and hooks are;
* its hook scripts: ``hooks/`` in its git folder;
* ``.gitmodules`` in a working tree: where its submodules come from, which git copies into the
  settings and fetches from;
* the steps of a rebase in progress (``rebase-merge/git-rebase-todo``), which run a command when
  the owner continues it;
* the ``.git`` file a linked worktree or a submodule keeps in place of the folder, which names the
  folder git reads all of the above from;
* the owner's own git settings, which git reads in every repository (``~/.gitconfig``, and
  ``git/config`` in ``$XDG_CONFIG_HOME``), and the machine's (an ``etc/gitconfig``), and the file
  ``GIT_CONFIG_GLOBAL`` or ``GIT_CONFIG_SYSTEM`` names for git to read in place of either
  (:func:`named_git_settings`).

A git folder is one named ``.git`` (a submodule's and a linked worktree's folders inside it
included), or any folder git would take for one, as it takes a bare repository: it holds ``HEAD``
and ``objects``, or ``HEAD`` and ``commondir``. Names are compared regardless of case, since a
case-insensitive disk opens ``.GIT/CONFIG`` as ``.git/config``. Everything else in a repository
stays the agent's to change: ``.gitignore``, ``.gitattributes``, ``.git/info/exclude`` and every
file of the project.

**The places whose entries run at the owner's login** (:data:`LOGIN`): macOS launch agents
(``~/Library/LaunchAgents/``); XDG autostart entries (``autostart/`` in ``$XDG_CONFIG_HOME``);
systemd's user units and drop-ins (``systemd/user/`` there and in ``$XDG_DATA_HOME``), its user
manager's settings (``systemd/user.conf`` and ``user.conf.d/``) and the session's environment
(``environment.d/``); and the X session scripts in her home folder (``.xprofile``,
``.xsessionrc``, ``.xsession``, ``.xinitrc``). Each folder whole. What is written there runs as her
at every login, outside any sandbox. Reading them is left alone.

**The owner's shell startup files** (:data:`SHELL`), which her shell runs as her each time it
starts, in every terminal she opens: ``.profile``, ``.bashrc``, ``.zshrc`` and the rest of
:data:`SHELL_STARTUP_FILES` in her home folder, zsh's in ``$ZDOTDIR``, and fish's
(:func:`owners_own`). Reading one, and running it in the agent's own shell (``source ~/.zshrc``),
changes nothing and is left alone.

**Who may sign in to this computer from elsewhere** (:data:`SIGN_IN`): her SSH folder
(:data:`SSH_FOLDER`, ``~/.ssh``), whole, which holds what the SSH server reads at a sign-in and what
her own SSH client reads and runs; and in her home folder the hosts and principals the older remote
logins and Kerberos accept (:data:`HOME_SIGN_IN_FILES`: ``.rhosts``, ``.shosts``, ``.k5login``,
``.k5users``). A change to one can let someone sign in as her, or run something as her, long after
the chat ends. Reading them stays the reading rules' business, as for every kind.

**A loop's own records** (:data:`LOOP`), in PersonalClaw's home: the loops' root (``loop/``), each
entry in it (a loop's folder as a whole, the loops' database and its companions), and in each
loop's folder the records the gateway writes for the loop and its workers only read
(:data:`LOOP_RECORD_FILES`, :data:`LOOP_RECORD_DIRS`, and one task's steer,
``guidance_<task>.txt``): its brief, its run state, the owner's steers and their history, its stop
file and cycle credits, its ledger, its walkthrough, its merges and the outputs later stages read.
Everything else in a loop's folder stays a worker's to write: its findings, its log, its
deliverable, the loop's question, the planner's own folder. A change to one of them is not code
that runs as the owner but the record the gateway keeps of the owner's loop, which only the
gateway writes. A word a command uses only as the folder a ``cd`` moves to is not a change to a
loop's folder (a worker writes its finding from there).

A write to any of them is code that runs as the owner, or a yes they never gave. Measured on
`main` before this module existed: the agent's shell — the native ``bash`` tool, sandboxed with
``(allow default)`` and read-only fences — wrote ``<home>/hooks/x-pre.sh``, made it executable, and
the next agent config ran it before every tool call; an ACP agent's own write and shell tools
were approved in an unattended turn with nothing screening the path. Measured before git's and the
shell's joined it: the native file tools wrote a repository's ``.git/hooks/pre-commit`` and
``.git/config`` in the workspace under every approval mode, and an agent CLI's own write and the
agent's shell did too.

Three layers answer it, each reading this module:

* **The fence** is the OS sandbox around the agent's shell, and it holds the home's paths
  (``sandbox._build_seatbelt_profile`` denies writes to each; the Linux launcher makes the home
  read-only and binds every other entry in it back writable, so a name is fenced whether its file
  exists yet or not; both pin the home so it cannot be moved aside). On macOS it holds the owner's
  own files too (:func:`owners_own`: her git settings and her shells' startup files, at paths that
  are known before the shell starts); the Linux launcher could hold those only by making her whole
  home folder read-only, while a ``~/.ssh`` that is there is held on its own. It holds whatever the
  command says, because it is the kernel refusing the write, not a reading of the text. It does not
  hold a repository's: git writes those itself in the agent's ordinary work (``git init``,
  ``git clone``, ``git remote add``, ``git push -u``), and a kernel rule cannot tell that from a
  planted setting (``docs/security/limitations.md`` says what is left).
* **The tool-call screen** (``hooks.HookManager.on_tool_call``, which every approval path consults
  before a card, an auto-approve or an unattended default) and the native ``bash`` tool refuse a
  call that names one of these paths and does more than read it, and say why (:func:`named_in`),
  whatever the chat's Trust, YOLO or a standing grant would answer. The gate an agent CLI asks
  before its own write, edit or patch runs reads the files the call's input names too
  (:func:`named_by_call`). That is defence in depth: a command can always be spelled so no reading
  of its text finds the path (``command_paths.strip_shell_quotes`` documents the same limit for
  credentials). The reading is the one the credential screen uses too
  (``command_paths.named_paths``), so what one learns to read the other reads, and with it the
  files the reading of the command establishes it writes (``command_effects``), so a ``git config``
  that sets a value names the settings it writes.
* **The write paths.** No file root reaches into the home except through a root that is itself
  inside it (``file_roots.within``), so the file explorer, file-backed artifacts, apps and the
  native file tools never name the home's. The native file tools refuse to change git's and the
  shell's wherever a place reaches them (``file_scope.FileScope.resolve``: a repository in the
  workspace, the owner's home folder when an allowed working directory covers it), an
  automation's files to change never name one (``write_scope``), and a file-backed artifact never
  points at one (``artifacts.source_files``), so no save of it writes one.

Reading them stays the reading rules' business (``security.is_sensitive_path``): what is guarded
here is who may change them. And the owner is untouched by all three layers — they edit their
own files with their own editor, and the gateway, which is not sandboxed, writes them for the
owner's surfaces.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from personalclaw.path_form import folded, kept_spellings

#: The files, by name under the home: the settings, the MCP servers it starts, and the record of
#: whether the home began as a new install and the lock it is decided under
#: (``durability.install_origin``), which a few of a new install's defaults read.
OWNER_ONLY_FILES: tuple[str, ...] = (
    "config.json",
    "mcp.json",
    "install-origin.json",
    "install-origin.lock",
)

#: The directories, by name under the home: everything inside them is owner-only.
OWNER_ONLY_DIRS: tuple[str, ...] = ("hooks", "agents", "grants")

#: The loops' root, by name under the home (``loop/files.loops_root``): it, and every entry in it.
LOOPS_ROOT = "loop"

#: A loop's own records, by name in its folder: what the gateway writes for the loop, and its
#: workers only read. ``tests/rails/test_a_loops_records_writer_census_tree.py`` holds every name
#: the gateway writes in a loop's folder to this list or to the worker's.
LOOP_RECORD_FILES: tuple[str, ...] = (
    "brief.md",
    "status.json",
    "guidance.txt",
    "nudges.json",
    "delivered_steers.json",
    "STOP",
    "credited.json",
    "events.jsonl",
    "journal.jsonl",
    "plan_session.json",
    "merges.jsonl",
)

#: A loop's own folders of records, by name in its folder: everything inside them.
LOOP_RECORD_DIRS: tuple[str, ...] = ("outputs", "artifacts")

#: One task's steer, by its name rule (``loop/files.valid_task_guidance_id``), as folded.
_TASK_STEER = re.compile(r"guidance_[a-z0-9_-]{1,64}\.txt")

#: A loop's id (``loop/files.valid_loop_id``), and the loops' database and its companions, by
#: the names a command may give them bare, from the loops' root.
_LOOP_ID = re.compile(r"[0-9a-f]{8}")
LOOPS_DB_NAMES: tuple[str, ...] = ("loops.db", "loops.db-wal", "loops.db-shm", "loops.db-journal")


#: The security log's own entries under a home (``sel``), which the sandbox fences for the
#: active home and the default one (:func:`audit_homes`). The key signs each row, so a process
#: that read it could write rows that pass the log's check. The log, its archive and the files an
#: earlier release's rotate left beside it, which the log adopts into its archive, hold every row
#: unmasked, which leave PersonalClaw's own process only masked (``sel.row_for_outside``). So none
#: of them is read or written from inside the sandbox, nor linked or cloned there: no row in them
#: is read, added, rewritten or removed. The tool server an agent CLI runs there reads none of
#: them: it hands its rows to its gateway (``sel.report_rows_to_the_gateway``). The files in the
#: spool are left writable on purpose: a process that holds no key leaves there the rows its
#: gateway did not answer for, and the gateway signs them as reported by it (``sel_intake``). The
#: spool's own entry is held where it is.
AUDIT_KEY = "sel_hmac.key"
AUDIT_LOG = "security_events.jsonl"
AUDIT_ARCHIVE = "sel_archive"
AUDIT_LOOSE_ARCHIVES = "security_events.*.bak.jsonl"
AUDIT_SPOOL = "sel_spool"


@dataclass(frozen=True)
class AuditEntry:
    """One of the security log's entries under a home: its name (a ``fnmatch`` pattern when
    *pattern*), whether it is a folder, and what the sandbox keeps from an agent-started process:
    reading and writing it (*hidden*), or only writing it."""

    name: str
    is_dir: bool = False
    hidden: bool = False
    pattern: bool = False


#: What the sandbox holds of the security log, at every level (``sandbox``).
AUDIT_FENCED: tuple[AuditEntry, ...] = (
    AuditEntry(AUDIT_KEY, hidden=True),
    AuditEntry(AUDIT_LOG, hidden=True),
    AuditEntry(AUDIT_ARCHIVE, is_dir=True, hidden=True),
    AuditEntry(AUDIT_LOOSE_ARCHIVES, hidden=True, pattern=True),
)

#: Every name the security log keeps under a home: what the sandbox fences, and the spool, which
#: it leaves open. A name the log's code joins onto its home is one of these (a rail holds it).
AUDIT_NAMES: tuple[str, ...] = (*(entry.name for entry in AUDIT_FENCED), AUDIT_SPOOL)

#: A wrapped launch's own folder in the spool (``sandbox._wrapped``). The launch is started with
#: this environment variable naming the folder, and its sandbox shows it that folder alone of the
#: spool, to read and write, so a launch that names another launch's folder is refused by the
#: fence. The spool's other entries: the rows of a process run without a sandbox (the flat layout
#: the spool had before), and :data:`AUDIT_SPOOL_LOCKS`, where each launch holds a lock for as
#: long as any of its processes runs (``sel_intake``).
AUDIT_SPOOL_LAUNCH_ENV = "PERSONALCLAW_SEL_SPOOL"
AUDIT_SPOOL_LOCKS = ".locks"
_SPOOL_LAUNCH = re.compile(r"[0-9a-f]{32}")


def spool_launch(name: str | None) -> str:
    """*name* when it names a launch's own folder in the spool (32 hex digits), else ``""``."""
    return name if name and _SPOOL_LAUNCH.fullmatch(name) else ""


#: What a home keeps as copies of its own state, or as its own text log, which no sandbox reads
#: (``sandbox.home_view_holds``): the snapshots folder, a restore's copy of what it replaced
#: (``snapshot``, which holds the security log's key and rows), the shard export
#: (``durability.shards``: the log's raw rows), the sync staging folder, the sync root with the
#: outbox's obligations and the conflict queue in it (``durability.sync_cycle``), and the
#: gateway's text log and its rotations (``cli_server``). Each matches a
#: ``durability.ignored.IGNORED`` pattern, which a rail holds. The folders among them are made
#: before a launch when a home has none (``sandbox._make_the_held_folders``), so a hide has them
#: to hold.
HOME_COPY_FOLDERS: tuple[str, ...] = ("snapshots", "shards", "outbox", "sync")
HOME_COPIES: tuple[str, ...] = (
    *HOME_COPY_FOLDERS,
    "pre-restore-*",
    "gateway.log",
    "gateway.log.*",
)

#: The gateway's local secret, which it writes into its home at each start: what signs the owner
#: in from this machine (``GET /api/token/local``, ``/api/logout``, a desktop's sign-in) and
#: what proves the owner is present (``owner_presence``). Held from every sandbox
#: (``sandbox.home_view_holds``).
LOCAL_SECRET = ".local_secret"

#: The gateway's internal credential, written beside :data:`LOCAL_SECRET` at each start with a
#: value of its own: what a tool server an agent CLI runs sends on the gateway's internal routes
#: (``X-Internal-Secret``, ``mcp_core._internal_secret``), and nothing else takes it. The one
#: secret a sandbox is shown, read-only (``sandbox.home_view_admits``).
INTERNAL_SECRET = ".internal_secret"

#: The kinds of owner-only place: PersonalClaw's own, in its home; git's; the shell's; the places
#: whose entries run at login; a loop's own records, in PersonalClaw's home; and the files that say
#: who may sign in to this computer from elsewhere.
HOME = "home"
GIT = "git"
SHELL = "shell"
LOGIN = "login"
LOOP = "loop"
SIGN_IN = "sign_in"

#: The places whose entries run at the owner's login: macOS launch agents, under her home folder;
#: XDG autostart entries, systemd's user units, its user manager's settings and the session's
#: environment, under ``$XDG_CONFIG_HOME``; systemd's user units under ``$XDG_DATA_HOME`` too; and
#: the X session scripts in her home folder. Folders, then files.
LAUNCH_AGENTS: tuple[str, str] = ("Library", "LaunchAgents")
LOGIN_CONFIG_DIRS: tuple[tuple[str, ...], ...] = (
    ("autostart",),
    ("systemd", "user"),
    ("systemd", "user.conf.d"),
    ("environment.d",),
)
LOGIN_CONFIG_FILES: tuple[tuple[str, ...], ...] = (("systemd", "user.conf"),)
LOGIN_DATA_DIRS: tuple[tuple[str, ...], ...] = (("systemd", "user"),)
X_SESSION_FILES: tuple[str, ...] = (".xprofile", ".xsessionrc", ".xsession", ".xinitrc")

#: A repository's git folder, by name; a linked worktree and a submodule keep a file of this name
#: in its place, which names the folder.
GIT_FOLDER = ".git"

#: In a git folder: its settings, and where a linked worktree's settings and hooks are.
GIT_SETTINGS: tuple[str, ...] = ("config", "config.worktree", "commondir")

#: In a git folder: the folder of hook scripts git runs.
GIT_HOOKS = "hooks"

#: In a git folder: the steps of a rebase in progress, which run a command when it is continued.
GIT_REBASE_STEPS: tuple[str, str] = ("rebase-merge", "git-rebase-todo")

#: In a working tree: where its submodules come from.
GIT_MODULES = ".gitmodules"

#: The machine's git settings, by the last two parts of their path (``/etc/gitconfig``, and the
#: ``etc/gitconfig`` beside an installed git).
GIT_SYSTEM_SETTINGS: tuple[str, str] = ("etc", "gitconfig")

#: The variables that name another file for git to read in place of the owner's git settings or
#: the machine's.
GIT_SETTINGS_VARIABLES: tuple[str, ...] = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM")

#: The startup files of the owner's shells, by name in her home folder: what each runs as her every
#: time it starts (sh's and bash's, zsh's, ksh's, and the csh family's).
SHELL_STARTUP_FILES: tuple[str, ...] = (
    ".profile",
    ".bashrc",
    ".bash_profile",
    ".bash_login",
    ".bash_logout",
    ".bash_aliases",
    ".zshenv",
    ".zprofile",
    ".zshrc",
    ".zlogin",
    ".zlogout",
    ".kshrc",
    ".mkshrc",
    ".cshrc",
    ".tcshrc",
    ".login",
    ".logout",
)

#: zsh's, which it reads from ``$ZDOTDIR`` too when that is set.
ZSH_STARTUP_FILES: tuple[str, ...] = (".zshenv", ".zprofile", ".zshrc", ".zlogin", ".zlogout")

#: The owner's SSH folder, in her home folder, whole: what the SSH server reads at a sign-in (the
#: keys and names it accepts, what it runs and sets for the session) and what her own SSH client
#: reads and runs, with every file a line in it may name there.
SSH_FOLDER = ".ssh"

#: The files in her home folder that let someone sign in as her without a password: the hosts the
#: older remote logins (and the SSH server's host-based sign-in) trust, and the principals Kerberos
#: accepts.
HOME_SIGN_IN_FILES: tuple[str, ...] = (".rhosts", ".shosts", ".k5login", ".k5users")

#: fish's, in ``fish`` in ``$XDG_CONFIG_HOME``: its startup file, and the folders it reads every
#: file of as it starts or as a command is first run.
FISH_STARTUP_FILES: tuple[str, ...] = ("config.fish",)
FISH_STARTUP_DIRS: tuple[str, ...] = ("conf.d", "functions")

#: What each kind of place is, as a refusal says it.
_WHAT: dict[str, str] = {
    HOME: "where PersonalClaw keeps what runs as the owner and what they allowed",
    GIT: "where git keeps what it reads and runs as the owner",
    SHELL: "where the owner's shell keeps what it runs as the owner each time it starts",
    LOGIN: "where the owner's system keeps what it runs as the owner at every login",
    LOOP: "where PersonalClaw keeps a loop's own records",
    SIGN_IN: "where the owner's system keeps who may sign in to this computer from elsewhere",
}

#: What the agent is told to do instead, for each kind.
_HINTS: dict[str, str] = {
    HOME: (
        "Leave PersonalClaw's own config, hooks, agent files and grants to the owner. Tell them "
        "what you would change and why."
    ),
    GIT: (
        "Leave git's settings and hook scripts to the owner. Tell them what you would change and "
        "why; a setting one git command needs can be passed to that command alone with "
        "git -c name=value."
    ),
    SHELL: (
        "Leave the owner's shell startup files to the owner. Tell them the line you would add "
        "and why; a setting one command needs can be given to that command alone."
    ),
    LOGIN: (
        "Leave what runs at the owner's login to the owner. Tell them what you would have run, "
        "when and why; work to repeat can be an automation, which they see and can stop."
    ),
    LOOP: (
        "Leave a loop's own records to PersonalClaw: its brief, the owner's steers and their "
        "history, its ledger and its plan. A steer from the owner reaches you in your cycle's "
        "message, and the owner changes a loop's brief or steers it from the loop's page. In the "
        "loop's folder, write only your findings file, FINDINGS.md, your deliverable and, when "
        "the brief allows, questions.json. Read a loop's record in a call of its own (or with "
        "your read tool), then write your file."
    ),
    SIGN_IN: (
        "Leave who may sign in to this computer to the owner. Tell them what access you need and "
        "why; a key to accept or a login to allow is theirs to add."
    ),
}


def _home() -> Path:
    # Resolved, never created: a check must not make the home it asks about.
    from personalclaw.config.loader import resolve_config_dir

    return Path(resolve_config_dir())


def owner_only_paths(home: Path | str | None = None) -> list[Path]:
    """Every owner-only path under *home* (the active home when None), files first."""
    root = Path(home) if home is not None else _home()
    return [root / name for name in OWNER_ONLY_FILES] + [root / name for name in OWNER_ONLY_DIRS]


def loop_roots(home: Path | str | None = None) -> list[str]:
    """The loops' root under *home* (the active home when None), in each spelling a write can
    name it by: as written and as its real path, which differ when the home sits behind a link."""
    root = (Path(home) if home is not None else _home()) / LOOPS_ROOT
    written = os.path.abspath(os.path.expanduser(str(root)))
    return list(dict.fromkeys([written, *map(_real, kept_spellings(written))]))


_LOOP_FILES = frozenset(folded(name) for name in LOOP_RECORD_FILES)
_LOOP_DIRS = frozenset(folded(name) for name in LOOP_RECORD_DIRS)


def audit_homes() -> list[str]:
    """The homes whose security log the sandbox fences (:data:`AUDIT_FENCED`), absolute: the
    active one, and the default one when the active home is another folder, the homes every
    credential guard covers (``security._pclaw_homes``). A dev gateway's or a test's home runs
    beside the owner's own, and an agent of the first must not change the second's log either."""
    from personalclaw.security import _pclaw_homes

    return list(dict.fromkeys(os.path.abspath(home) for home in _pclaw_homes()))


def _real(path: Path | str) -> str:
    return os.path.realpath(os.path.expanduser(str(path)))


def named_git_settings() -> list[str]:
    """The files git reads in place of the owner's or the machine's git settings because the
    environment names them (:data:`GIT_SETTINGS_VARIABLES`), absolute, ``~`` written out. Read
    from the environment at each call, as :func:`owners_own` reads ``$XDG_CONFIG_HOME``. A
    relative value, which git would read from wherever it runs, and the null device, which keeps no
    settings, name nothing here."""
    named: list[str] = []
    for variable in GIT_SETTINGS_VARIABLES:
        value = os.path.expanduser(os.environ.get(variable, "").strip())
        if os.path.isabs(value) and _real(value) != _real(os.devnull):
            named.append(value)
    return named


def owners_own() -> list[tuple[str, bool, str]]:
    """The owner's own files in her home folder that make her tools run commands as her, each as
    ``(path, is_dir, kind)``, absolute as her tools name them: her git settings, which git reads
    in every repository (``~/.gitconfig``, and ``git/config`` in ``$XDG_CONFIG_HOME``,
    ``~/.config`` when unset, and the files the environment names in place of them,
    :func:`named_git_settings`), her shells' startup files (:data:`SHELL_STARTUP_FILES` in her
    home folder, zsh's in ``$ZDOTDIR`` as well, and fish's), the places whose entries run at her
    login (:func:`login_places`) and the files that say who may sign in (:func:`sign_in_places`).
    Read from the environment at each call, as her tools read it, and the home folder as the
    sandbox's profile reads it, so the two name the same files."""
    user = str(Path.home())
    named = os.environ.get("XDG_CONFIG_HOME", "").strip()
    # A relative one is ignored, as git and fish ignore it.
    xdg = named if os.path.isabs(named) else os.path.join(user, ".config")
    own = [
        (os.path.join(user, ".gitconfig"), False, GIT),
        (os.path.join(xdg, "git", "config"), False, GIT),
    ]
    own += [(path, False, GIT) for path in named_git_settings()]
    own += [(os.path.join(user, name), False, SHELL) for name in SHELL_STARTUP_FILES]
    zdotdir = os.path.expanduser(os.environ.get("ZDOTDIR", "").strip())
    if os.path.isabs(zdotdir):
        own += [(os.path.join(zdotdir, name), False, SHELL) for name in ZSH_STARTUP_FILES]
    fish = os.path.join(xdg, "fish")
    own += [(os.path.join(fish, name), False, SHELL) for name in FISH_STARTUP_FILES]
    own += [(os.path.join(fish, name), True, SHELL) for name in FISH_STARTUP_DIRS]
    own += login_places()
    own += sign_in_places()
    return list(dict.fromkeys(own))


def login_places() -> list[tuple[str, bool, str]]:
    """The places whose entries run at the owner's login (:data:`LOGIN`), each as ``(path, is_dir,
    LOGIN)`` like :func:`owners_own`'s: ``~/Library/LaunchAgents``; ``autostart``,
    ``systemd/user``, ``systemd/user.conf``, ``systemd/user.conf.d`` and ``environment.d`` in
    ``$XDG_CONFIG_HOME`` (``~/.config`` when unset); ``systemd/user`` in ``$XDG_DATA_HOME``
    (``~/.local/share`` when unset); and the X session scripts in her home folder. Each variable is
    read as :func:`owners_own` reads ``$XDG_CONFIG_HOME``: a relative one is ignored."""
    user = str(Path.home())

    def xdg(variable: str, default: str) -> str:
        named = os.environ.get(variable, "").strip()
        return named if os.path.isabs(named) else os.path.join(user, default)

    config = xdg("XDG_CONFIG_HOME", ".config")
    data = xdg("XDG_DATA_HOME", os.path.join(".local", "share"))
    places = [(os.path.join(user, *LAUNCH_AGENTS), True)]
    places += [(os.path.join(config, *parts), True) for parts in LOGIN_CONFIG_DIRS]
    places += [(os.path.join(data, *parts), True) for parts in LOGIN_DATA_DIRS]
    places += [(os.path.join(config, *parts), False) for parts in LOGIN_CONFIG_FILES]
    places += [(os.path.join(user, name), False) for name in X_SESSION_FILES]
    return [(place, is_dir, LOGIN) for place, is_dir in places]


def sign_in_places() -> list[tuple[str, bool, str]]:
    """The places that say who may sign in to this computer from elsewhere (:data:`SIGN_IN`), each
    as ``(path, is_dir, SIGN_IN)`` like :func:`owners_own`'s: her SSH folder whole, and
    :data:`HOME_SIGN_IN_FILES` in her home folder, where the older remote logins and Kerberos read
    them."""
    user = str(Path.home())
    places = [(os.path.join(user, SSH_FOLDER), True, SIGN_IN)]
    places += [(os.path.join(user, name), False, SIGN_IN) for name in HOME_SIGN_IN_FILES]
    return places


def _is_git_folder(folder: str) -> bool:
    """Whether git would take *folder* for a git folder whatever its name: it holds ``HEAD`` and
    ``objects`` (a bare repository's), or ``HEAD`` and ``commondir`` (a linked worktree's)."""
    if not os.path.isfile(os.path.join(folder, "HEAD")):
        return False
    return os.path.isdir(os.path.join(folder, "objects")) or os.path.isfile(
        os.path.join(folder, "commondir")
    )


def _is_gits(spelling: str) -> bool:
    """Whether *spelling*, an absolute path, is one of git's own settings or hook scripts, or lies
    in its hooks folder (:data:`GIT`)."""
    parts = Path(spelling).parts
    folded = [part.casefold() for part in parts]
    if len(parts) < 2:
        return False
    if folded[-1] == GIT_MODULES or tuple(folded[-2:]) == GIT_SYSTEM_SETTINGS:
        return True
    if folded[-1] == GIT_FOLDER:
        # The file a linked worktree or a submodule keeps in place of its git folder; the folder
        # itself is what its contents are.
        return os.path.lexists(spelling) and not os.path.isdir(spelling)
    for at in range(1, len(parts) - 1):
        below = folded[at + 1 :]
        named = tuple(below[-2:]) == GIT_REBASE_STEPS
        if folded[at] == GIT_FOLDER:
            # A submodule's and a linked worktree's folders lie inside it, so its settings and
            # hooks are matched at any depth below.
            if below[-1] in GIT_SETTINGS or GIT_HOOKS in below or named:
                return True
        elif (
            below[0] == GIT_HOOKS
            or (len(below) == 1 and below[0] in GIT_SETTINGS)
            or tuple(below) == GIT_REBASE_STEPS
        ) and _is_git_folder(os.path.join(*parts[: at + 1])):
            return True
    return False


class _Places:
    """The owner-only places, resolved once for a check of many paths (every path a command
    names), with the home in use when *home* is None. Compared regardless of case and in one
    Unicode form (``path_form.folded``), since a case-insensitive disk opens ``CONFIG.JSON``
    as ``config.json``, and a disk may keep or hand back a letter composed or decomposed."""

    def __init__(self, home: Path | str | None = None) -> None:
        root = Path(home) if home is not None else _home()
        named: list[tuple[str, bool, str]] = [
            (str(root / n), False, HOME) for n in OWNER_ONLY_FILES
        ]
        named += [(str(root / name), True, HOME) for name in OWNER_ONLY_DIRS]
        named += owners_own()
        self._files: dict[str, str] = {}
        self._dirs: list[tuple[str, str]] = []
        for path, is_dir, kind in named:
            written = os.path.abspath(os.path.expanduser(path))
            for spelling in {os.path.abspath(path), *map(_real, kept_spellings(written))}:
                if is_dir:
                    self._dirs.append((folded(spelling), kind))
                else:
                    self._files.setdefault(folded(spelling), kind)
        self._loops = [folded(spelling) for spelling in loop_roots(root)]

    def kind_of(self, path: Path | str) -> str:
        """:func:`kind_of`, against the places resolved when this was made."""
        target = _real(path)
        written = os.path.abspath(os.path.expanduser(str(path)))
        for spelling in dict.fromkeys((target, written)):
            form = folded(spelling)
            if kind := self._files.get(form):
                return kind
            for base, holds in self._dirs:
                if form == base or form.startswith(base + os.sep):
                    return holds
            if self._in_loops(form) is not None:
                return LOOP
        if any(_is_gits(spelling) for spelling in dict.fromkeys((target, written))):
            return GIT
        return ""

    def _in_loops(self, form: str) -> int | None:
        """How deep a loop's own record *form* (folded) lies under the loops' root: 0 for the root,
        1 for an entry in it (a loop's folder as a whole, the loops' database), 2 or more for a
        record in a loop's folder; ``None`` for a path that is none of them."""
        for base in self._loops:
            if form == base:
                return 0
            if not form.startswith(base + os.sep):
                continue
            parts = form[len(base) + 1 :].split(os.sep)
            if len(parts) == 1:
                return 1
            name = parts[1]
            if len(parts) == 2 and (name in _LOOP_FILES or _TASK_STEER.fullmatch(name)):
                return 2
            if name in _LOOP_DIRS:
                return len(parts)
        return None

    def is_loop_folder(self, path: Path | str) -> bool:
        """Whether *path* is the loops' root or one loop's folder as a whole: where a worker's
        ``cd`` takes it to write its own files, which is not a change to the folder."""
        for spelling in dict.fromkeys(
            (_real(path), os.path.abspath(os.path.expanduser(str(path))))
        ):
            if self._in_loops(folded(spelling)) in (0, 1):
                return True
        return False


def kind_of(path: Path | str, home: Path | str | None = None) -> str:
    """Which kind of owner-only place *path* is, or lies inside: :data:`HOME`, :data:`GIT`,
    :data:`SHELL`, :data:`LOGIN`, :data:`LOOP`, :data:`SIGN_IN`, or ``""`` for none.

    Compared by real path, so a symlink or ``..`` that lands on one is one; git's as written too
    (``~`` and ``..`` resolved), since a linked ``.git`` folder's real path need not say so."""
    return _Places(home).kind_of(path)


def is_owner_only(path: Path | str, home: Path | str | None = None) -> bool:
    """Whether *path* is, or lies inside, an owner-only path (:func:`kind_of`)."""
    return bool(kind_of(path, home))


def _only_sourced(text: str) -> frozenset[str]:
    """The words *text* names nowhere but as the file a ``source`` or ``.`` runs, as the shell
    splits it (``shell_syntax``); none for a command the reader does not parse, so such a command
    is read for every path it names."""
    from personalclaw.shell_syntax import lex, simple_commands

    tokens = lex(text)
    commands = simple_commands(tokens) if tokens is not None else None
    sourced: set[str] = set()
    elsewhere: set[str] = set()
    for one in commands or ():
        words = [word.text for word in one.words]
        if len(words) > 1 and words[0] in ("source", "."):
            sourced.add(words[1])
            elsewhere.update(words[2:])
        else:
            elsewhere.update(words)
        elsewhere.update(target.text for _redirect, target in one.redirects)
    return frozenset(sourced - elsewhere)


def _only_cd(text: str) -> frozenset[str]:
    """The words *text* names nowhere but as the folder a ``cd`` or ``pushd`` moves to, as the
    shell splits it; none for a command the reader does not parse."""
    from personalclaw.shell_syntax import lex, simple_commands

    tokens = lex(text)
    commands = simple_commands(tokens) if tokens is not None else None
    moved: set[str] = set()
    elsewhere: set[str] = set()
    for one in commands or ():
        words = [word.text for word in one.words]
        if len(words) == 2 and words[0] in ("cd", "pushd"):
            moved.add(words[1])
        else:
            elsewhere.update(words)
        elsewhere.update(target.text for _redirect, target in one.redirects)
    return frozenset(moved - elsewhere)


def _names_a_loops(word: str) -> bool:
    """Whether a bare *word* may name a loop's own record from the folder it is read in: one
    task's steer, or a loop's folder by its id. Judged by the path it names (:func:`kind_of`), so
    the same word anywhere else is nothing."""
    form = folded(word)
    return bool(_TASK_STEER.fullmatch(form) or _LOOP_ID.fullmatch(form))


@dataclass(frozen=True)
class Named:
    """A word that names an owner-only path, as a command or a call wrote it, and which kind of
    place that is (:data:`HOME`, :data:`GIT`, :data:`SHELL`, :data:`LOGIN`, :data:`LOOP` or
    :data:`SIGN_IN`)."""

    word: str
    kind: str


def named_in(
    text: str,
    *,
    cwd: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
) -> Named | None:
    """The owner-only path *text* — a shell command or a tool call's title — names, or ``None``.

    Every path the command names, read the way its shell would find it
    (:func:`~personalclaw.command_paths.named_paths`: ``~`` and ``$HOME`` written out, a relative
    one against *cwd* and every folder a ``cd`` moves to, the workspace when None, where the
    agent's tools run), is checked with :func:`kind_of`. So ``cd .. && echo x > hooks/a.sh``
    names ``<home>/hooks`` from the workspace. So is every file the reading of the command
    establishes it writes (``command_effects``): ``git config core.hooksPath x`` names no file and
    writes the repository's ``.git/config``. A word the command names only as the file a
    ``source`` or ``.`` runs is not one: the shell reads that file, and changes nothing in it
    (``source ~/.zshrc && nvm use 20``). Defence in depth, never the fence: a command can build the
    path out of pieces no reading of its text sees, which is what the OS sandbox is for, where it
    holds them.
    """
    from personalclaw.command_effects import command_effects
    from personalclaw.command_paths import named_paths

    root = Path(home) if home is not None else _home()
    places = _Places(root)
    sourced = _only_sourced(text)
    moved_to = _only_cd(text)
    for word, path in named_paths(
        text,
        cwd=cwd,
        home=root,
        names=OWNER_ONLY_FILES + LOOP_RECORD_FILES + LOOP_RECORD_DIRS + LOOPS_DB_NAMES,
        named=_names_a_loops,
    ):
        if word in sourced:
            continue
        kind = places.kind_of(path)
        if kind == LOOP and word in moved_to and places.is_loop_folder(path):
            continue
        if kind:
            return Named(word, kind)
    if cwd is not None:
        start = Path(cwd)
    else:
        from personalclaw.config.loader import memory_root

        start = memory_root(root)
    for target in sorted(command_effects(text).targets):
        written = Path(os.path.expanduser(target))
        if kind := places.kind_of(written if written.is_absolute() else start / written):
            return Named(target, kind)
    return None


def named_by_call(
    title: str,
    tool_input: Any,
    command: str = "",
    *,
    cwd: str | os.PathLike[str] | None = None,
) -> Named | None:
    """The owner-only path a call put to an approval gate names in its input, for a call that may
    change it, or ``None``.

    An agent CLI brings write, edit and patch tools of its own, which PersonalClaw's file tools'
    checks never see: the gate the CLI asks before a call runs
    (``acp.permission_authority.screen_tool_call``) has only the call's title and input. The hook
    chain reads the title and the command the call runs (:func:`named_in`); this reads the files
    under the keys the input names a file by, a patch's changes included, from *cwd*
    (``file_scope.files_named_by``, the memory screen's reading). A call that only reads
    (``file_scope.call_reads``) is left to the read rules, and a call to one of PersonalClaw's own
    tools to that tool, which holds the rule itself. Deny-only, so reading more can only refuse
    more."""
    from personalclaw.acp.mcp_servers import names_core_tool
    from personalclaw.file_scope import call_reads, files_named_by

    if names_core_tool(title, tool_input) or call_reads(title, command):
        return None
    places = _Places()
    for word, path in files_named_by(tool_input, cwd=cwd):
        if kind := places.kind_of(path):
            return Named(word, kind)
    return None


def refusal(named: Named) -> str:
    """Why a call that names *named* did not run — read by the agent and, in a chat, by the
    owner in the transcript."""
    return (
        f"Blocked: “{named.word}” is {_WHAT[named.kind]}, and an agent may not change it. Only "
        "the owner changes it, outside the chat."
    )


def hint(kind: str) -> str:
    """What the agent is told to do instead of changing an owner-only path of *kind*."""
    return _HINTS[kind]
