"""What git's own words, and the shell around them, say about a repository being made.

Read for :mod:`personalclaw.command_effects`: git's global options (what comes before its
subcommand), the subcommands that make a repository and the ways a command hands one settings of
its own (an option, a variable in front of git, an export, ``set -a``, a file sourced, an ``eval``
or an alias), and the loose word reading a line the shell reader cannot split falls back on.
"""

from __future__ import annotations

import re

from personalclaw.command_shell import _assignments, _lead, is_git
from personalclaw.shell_syntax import Simple, Word

#: Where a line this reader cannot split is cut into the words its delete programs are looked for
#: in: blanks, the shell's operators and grouping, and the start of an expansion. Quotes and
#: backslashes are dropped first, so a quoted or escaped program name is still its name.
_LOOSE_BREAKS = re.compile(r"[\s;&|()<>{}`$,]+")


def _text_makes_a_repository(text: str) -> bool:
    """Whether *text*, read as loose words, names git and a subcommand that makes a repository."""
    words = [w for w in _LOOSE_BREAKS.split(re.sub(r"[\\'\"]", "", text)) if w]
    return "git" in {w.rsplit("/", 1)[-1] for w in words} and bool(_GIT_CREATES & set(words))


#: ``.`` where a command starts, sourcing the file after it (``git add .`` names a folder). The
#: blanks before it leave out the newline, a start of its own, so each start reads only its own
#: blanks: a line of many newlines is read once, not once from each.
_SOURCES_A_FILE = re.compile(r"(?:^|[;&|{}()\n]|\b(?:then|do|else)\b)[^\S\n]*\.\s+\S")


def _names_new_repository_settings(command: str) -> bool:
    """Whether *command*, a line this reader cannot split into commands (a function's body, a
    subshell), makes a repository with git and names a way to hand it settings of its own
    (``command_effects._new_repository_settings``): read so, since what the reading cannot split
    it cannot say stays clear of them."""
    if not _text_makes_a_repository(command):
        return False
    words = [w for w in _LOOSE_BREAKS.split(re.sub(r"[\\'\"]", "", command)) if w]
    names = {w.rsplit("/", 1)[-1] for w in words}
    return (
        any(
            w.startswith(_GIT_CREATE_SETTINGS_ENV)
            or w.startswith(("--template", "--config"))
            or w.partition("=")[0].lower() == "init.templatedir"
            for w in words
        )
        or ("clone" in words and "-c" in words)
        or bool({"source", "eval", "alias"} & names)
        or _SOURCES_A_FILE.search(command) is not None
    )


_GIT_GLOBAL_FLAGS = frozenset({"--no-pager", "-P", "--no-optional-locks"})
#: Global options that change what git runs or where it looks, and take the next word.
_GIT_GLOBAL_VALUED = frozenset(
    {"-c", "--config-env", "--git-dir", "--work-tree", "--namespace", "--super-prefix"}
)
#: The same written with their value (``--git-dir=…``), and the ones that take none.
_GIT_GLOBAL_OTHER = (
    "--git-dir=",
    "--work-tree=",
    "--namespace=",
    "--config-env=",
    "--super-prefix=",
    "--exec-path",
    "--paginate",
    "-p",
    "--bare",
    "--literal-pathspecs",
    "--glob-pathspecs",
    "--noglob-pathspecs",
    "--icase-pathspecs",
    "--no-replace-objects",
    "--no-lazy-fetch",
)


#: The subcommands that make a repository, and so write its settings from nothing.
_GIT_CREATES = frozenset({"init", "clone"})
#: The options of theirs that bring settings of the command's own into the new repository: a
#: template folder holding a ``config``, and a clone's ``-c``/``--config``.
_GIT_CREATE_SETTINGS = frozenset({"--template", "-c", "--config"})
#: The variables, set in front of git, that do the same: a template folder, and settings handed
#: to git by its environment (``GIT_CONFIG_COUNT``'s, ``GIT_CONFIG_PARAMETERS``, a settings file).
_GIT_CREATE_SETTINGS_ENV = ("GIT_TEMPLATE_DIR", "GIT_CONFIG")


#: What runs the builtin after it as that builtin, past a function or an alias of its name.
_AS_BUILTIN = frozenset({"builtin", "command"})


def _past_builtin(words: list[Word], k: int) -> int:
    """Where the builtin *words* run from *k* is named: past ``builtin`` and ``command`` and their
    options, so ``builtin export`` and ``command -p export`` read as ``export``. ``command -v`` and
    ``-V`` only say what a name is, so a command with them is left at *k*."""
    i = k
    while i < len(words) and words[i].text in _AS_BUILTIN:
        i += 1
        while i < len(words) and words[i].text.startswith("-"):
            if "v" in words[i].text.lower():
                return k
            i += 1
    return i if i < len(words) else k


def _builtin_of(one: Simple) -> tuple[str, list[Word]]:
    """The program *one* runs and the words it is given, as :func:`_program_of` reads them, past
    ``builtin`` and ``command`` (:func:`_past_builtin`)."""
    k = _past_builtin(one.words, _lead(one.words)[0])
    return (one.words[k].text, one.words[k + 1 :]) if k < len(one.words) else ("", [])


def _runs_unseen(name: str, args: list[Word]) -> bool:
    """Whether builtin *name* with *args* may run in the shell itself what this reading does not
    read: a file it sources (``source``, ``.``), words ``eval`` parses again, or an alias, which a
    shell expands into the commands after it. Read so, never parsed a second time."""
    return name in ("source", ".") or (name in ("eval", "alias") and bool(args))


def _exports_git_settings(builtin: Word, args: list[Word]) -> bool:
    """Whether ``export`` (or ``declare -x`` / ``typeset -x``) *args* hands git's settings to every
    git after it in the command (:data:`_GIT_CREATE_SETTINGS_ENV`), a repository made with them
    included: read as a write of a repository's settings in itself, as an exported commit identity
    is read as giving one."""
    exported = _exporting(builtin.text, args)
    names = [w.text.partition("=")[0] for w in args if not w.text.startswith("-")]
    return exported and any(n.startswith(_GIT_CREATE_SETTINGS_ENV) for n in names)


def _exporting(name: str, args: list[Word]) -> bool:
    """Whether builtin *name* with *args* exports what it sets: ``export``, and ``declare``,
    ``typeset`` or ``local`` with ``-x``."""
    return name == "export" or (
        name in ("declare", "typeset", "local")
        and any(w.text.startswith("-") and "x" in w.text for w in args)
    )


def _sets_allexport(name: str, args: list[Word]) -> bool:
    """Whether ``set`` *args* exports every variable set after it (``set -a``, ``-o allexport``)."""
    return name == "set" and any(
        w.text == "allexport" or (w.text[:1] == "-" and w.text[1:2] != "-" and "a" in w.text)
        for w in args
    )


def _makes_a_repository(one: Simple) -> bool:
    k, _relays = _lead(one.words)
    words = one.words
    return k < len(words) and is_git(words[k]) and _creates_a_repository(words[k + 1 :])


def _aliases_a_repository(one: Simple) -> bool:
    """Whether *one* defines an alias that makes a repository with git, or one whose words are
    not all written out: what the alias's name runs later is then a repository being made."""
    name, args = _builtin_of(one)
    if name != "alias" or not args:
        return False
    values = " ".join(w.text.partition("=")[2] or w.text for w in args)  # `gi=git init …`
    return any(w.opaque for w in args) or _text_makes_a_repository(values)


def _hands_new_repository_settings(simple: list[Simple]) -> bool:
    """Whether a command in which git makes a repository hands it settings of its own through the
    shell, in a way one simple command's reading cannot see: ``GIT_TEMPLATE_DIR`` or a
    ``GIT_CONFIG*`` name assigned after ``set -a`` (which exports it), or an export (``declare``,
    ``typeset`` or ``local`` ``-x``) whose name is not written out, read as one of them (it fails
    closed), or a file sourced (``source``, ``.``) or words ``eval`` runs that the reading cannot
    see, either of which may set anything."""
    if not any(_makes_a_repository(one) or _aliases_a_repository(one) for one in simple):
        return False
    allexport = False
    for one in simple:
        k, _relays = _assignments(one.words)
        names = [w.text.partition("=")[0] for w in one.words[:k]]
        if allexport and any(n.startswith(_GIT_CREATE_SETTINGS_ENV) for n in names):
            return True
        name, args = _builtin_of(one)
        if _runs_unseen(name, args):
            return True
        operands = [w for w in args if not w.text.startswith("-")]
        if _exporting(name, args) and any(w.opaque or "$" in w.text for w in operands):
            return True
        allexport = allexport or _sets_allexport(name, args)
    return False


def _creates_a_repository(args: list[Word]) -> bool:
    """Whether git's *args* (after ``git``) run a subcommand that makes a repository: past the
    global options, as ``command_effects``' git reader reads them."""
    i = 0
    while i < len(args):
        text = args[i].text
        if text in _GIT_GLOBAL_FLAGS or text.startswith(_GIT_GLOBAL_OTHER):
            i += 1
        elif text == "-C" or text in _GIT_GLOBAL_VALUED:
            i += 2
        else:
            return text in _GIT_CREATES
    return False


def _gives_new_repository_settings(assignments: list[Word], args: list[Word]) -> bool:
    """Whether *assignments* set in front of ``git`` *args* hand settings of their own to the
    repository it makes (:data:`_GIT_CREATE_SETTINGS_ENV`)."""
    names = [w.text.partition("=")[0] for w in assignments]
    return any(n.startswith(_GIT_CREATE_SETTINGS_ENV) for n in names) and _creates_a_repository(
        args
    )


#: Git settings (``-c key=value``) that can send it to another host than the one it names, or
#: have it write elsewhere: URL rewrites, proxies, remotes, the ssh it runs, included settings.
_GIT_ELSEWHERE_KEYS = (
    "url.",
    "http.",
    "https.",
    "remote.",
    "protocol.",
    "include.",
    "includeif.",
    "ssh.",
    "submodule.",
    "fetch.",
    "push.",
    "core.sshcommand",
    "core.gitproxy",
    "core.worktree",
)


def _git_sends_elsewhere(option: str, value: Word) -> bool:
    """Whether git's global *option* given *value* may send it to another host or folder than
    the ones its command names."""
    if option in ("-c", "--config-env"):
        key = value.text.split("=", 1)[0].lower()
        return value.opaque or key.startswith(_GIT_ELSEWHERE_KEYS)
    return option in ("--git-dir", "--work-tree", "--exec-path")
