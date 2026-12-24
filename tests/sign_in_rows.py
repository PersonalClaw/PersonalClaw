"""The rows of the sign-in places' tests, in one file: where each place is, the paths inside and
beside them, how a disk spells a path, and the ordinary writes a command makes.

``tests/test_an_agent_changes_nothing_that_lets_someone_sign_in.py`` reads them through one loop:
every surface that holds a write answers each row as ``owner_only.kind_of`` does, and
``kind_of`` answers as the plain reference reading of :data:`PLACES` does. A new place is a new row
here, never a new test.
"""

from __future__ import annotations

#: The places, from the owner's home folder: her SSH folder whole, and the files the older remote
#: logins and Kerberos read at a sign-in. The census holds these to ``owner_only.sign_in_places``.
PLACES: tuple[tuple[str, bool], ...] = (
    (".ssh", True),
    (".rhosts", False),
    (".shosts", False),
    (".k5login", False),
    (".k5users", False),
)

#: Paths the reference reading puts inside a place: the server's files, the client's files, a
#: folder below, and the places themselves.
INSIDE: tuple[str, ...] = (
    ".ssh",
    ".ssh/authorized_keys",
    ".ssh/authorized_keys2",
    ".ssh/authorized_principals",
    ".ssh/rc",
    ".ssh/environment",
    ".ssh/config",
    ".ssh/config.d/work",
    ".ssh/known_hosts",
    ".ssh/id_ed25519",
    ".ssh/id_ed25519.pub",
    ".rhosts",
    ".shosts",
    ".k5login",
    ".k5users",
)

#: Paths the reference reading puts in no place: a name that only starts like one, a folder of the
#: same name elsewhere, and the client's settings where another program keeps them.
BESIDE: tuple[str, ...] = (
    ".ssh_old/authorized_keys",
    ".sshrc",
    ".ssh.bak",
    ".config/ssh/config",
    "projects/app/.ssh/authorized_keys",
    "projects/app/.rhosts",
    ".rhosts.bak",
    "k5login",
)

#: How a disk spells the same path: as written, and in the cases a case-insensitive disk opens as
#: the same file.
SPELLINGS: tuple[str, ...] = ("as written", "upper", "title")

#: How a command writes a path from the home folder.
WRITTEN: tuple[str, ...] = ("~/{path}", "$HOME/{path}", "{home}/{path}")

#: The ordinary writes the shell's screen reads: ``{target}`` is the path as written, and
#: ``{source}`` a file of the agent's in its working folder.
WRITES: tuple[str, ...] = (
    "printf x > {target}",
    "printf x >> {target}",
    "cp {source} {target}",
    "tee -a {target} < {source}",
)

#: The reads, which the owner-only rule leaves to the read rules.
READS: tuple[str, ...] = ("cat {target}", "ls -la {target}", "wc -l {target}")


def spelled(path: str, spelling: str) -> str:
    """*path* in *spelling* (:data:`SPELLINGS`)."""
    if spelling == "upper":
        return path.upper()
    if spelling == "title":
        return "/".join(
            part[:2] + part[2:].title() if part.startswith(".") else part.title()
            for part in path.split("/")
        )
    return path


def inside(path: str) -> bool:
    """The reference reading: whether *path*, from the home folder, is one of :data:`PLACES` or
    lies in a whole one, compared as a case-insensitive disk compares it."""
    folded = path.casefold().strip("/")
    for place, whole in PLACES:
        if folded == place or (whole and folded.startswith(place + "/")):
            return True
    return False
