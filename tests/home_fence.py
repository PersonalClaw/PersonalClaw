"""The fence the Linux sandbox puts on PersonalClaw's home, stood in for in one process on any host.

On Linux an agent CLI runs in the host's sandbox, and so does the tool server it starts
(``personalclaw mcp-core``). The sandbox binds the home onto itself read-only and binds back
writable only the folders a sandbox writes in that are there at launch, the tool server's among
them (``sandbox_writes.linux_launch``). Inside it nothing can be added, replaced, renamed or
removed at the top of the home, and nothing outside those folders is written; anything in one of
them is. A folder the gateway replaces while the process runs is a new one the process can only
read.

The security log's entries are fenced like the owner-only ones (``owner_only.AUDIT_FENCED``), and
none of them is read, the key, the log, its archive or a loose archive. Of the home's other entries
the stand-in shows at launch the ones the home view admits (``sandbox.home_view_admits``), as the
real launcher does.
Of the spool, a launch reads and writes its own folder alone
(``owner_only.AUDIT_SPOOL_LAUNCH_ENV``); of the folder of each file the home in use shows alone
(``sandbox.home_view_files_in_use``), those files alone, and nothing in it is made or removed.

This module stands in for that fence where the host offers no such sandbox, for the one process it
is the ``sitecustomize`` of (:func:`fenced`): each operation the fence would refuse that the
process makes from Python is refused with the error the kernel gives (EROFS), an open of the
hidden key with EACCES, and recorded in a log a test reads (:func:`refused`). What a process
writes below Python (SQLite's journal) is not seen; the real sandbox is driven on a Linux host that
runs it.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

#: The home to fence, and where each refusal is recorded, as the fenced process reads them.
HOME_VARIABLE = "PERSONALCLAW_TEST_FENCED_HOME"
LOG_VARIABLE = "PERSONALCLAW_TEST_FENCE_LOG"

_WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
#: The operations that change an entry's name or presence, by the audit event each raises, with the
#: positions of the paths in its arguments.
_NAMING = {
    "os.mkdir": (0,),
    "os.rename": (0, 1),
    "os.remove": (0,),
    "os.rmdir": (0,),
    "os.symlink": (1,),
    "os.link": (1,),
}


def fenced(folder: Path, home: Path, log: Path) -> dict[str, str]:
    """The environment that starts a Python process with *home* fenced: this module copied into
    *folder* as its ``sitecustomize``, and where its refusals go (*log*)."""
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(__file__, folder / "sitecustomize.py")
    return {"PYTHONPATH": str(folder), HOME_VARIABLE: str(home), LOG_VARIABLE: str(log)}


def refused(log: Path) -> list[dict[str, Any]]:
    """Each operation the fence refused, as recorded: the audit event and the path it named."""
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]


def _inode(path: str) -> tuple[int, int] | None:
    """The device and inode of the entry at *path*, or None when there is none."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return info.st_dev, info.st_ino


def _install(home: str, log: str) -> None:
    import fnmatch

    from personalclaw import sandbox_writes
    from personalclaw.owner_only import AUDIT_FENCED

    root = os.path.realpath(home)
    hidden = [entry.name for entry in AUDIT_FENCED if entry.hidden]
    # What each hidden name starts with, so an open that names none of them is let by at once.
    stems = [name.split("*", 1)[0] for name in hidden]

    from personalclaw.owner_only import AUDIT_SPOOL, AUDIT_SPOOL_LAUNCH_ENV, spool_launch
    from personalclaw.sandbox import home_view_admits, home_view_files_in_use

    # The home view (`sandbox.home_view_admits`): the entries it admits are shown at launch, as the
    # real launcher shows them. Of the spool, the launch's own folder alone is shown and written; of
    # the folder of each file the home in use alone shows (`sandbox.home_view_files_in_use`), those
    # files alone, as the launcher's empty read-only folder over it shows them. The view is the one
    # an agent CLI's launch is given, whose sandbox the tool server runs in
    # (`sandbox_writes.serving_tools`), as the folders bound back below are, in the home in use.
    with sandbox_writes.serving_tools():
        in_use = home_view_files_in_use()
        admitted = {*home_view_admits(), *(f.split(os.sep, 1)[0] for f in in_use)}
    shown_alone = {os.path.join(root, f) for f in in_use}
    alone_in = {os.path.dirname(f) for f in shown_alone}
    launch = spool_launch(os.environ.get(AUDIT_SPOOL_LAUNCH_ENV))
    own_spool = os.path.join(root, AUDIT_SPOOL, launch) if launch else ""
    unshown: dict[str, tuple[int, int]] = {}
    for name in os.listdir(root):
        if name not in admitted:
            info = os.lstat(os.path.join(root, name))
            unshown[name] = (info.st_dev, info.st_ino)

    def in_own_spool(path: Any) -> bool:
        full = os.path.realpath(os.fsdecode(path))
        return bool(own_spool) and full.startswith(own_spool + os.sep)

    def in_a_folder_shown_alone(path: Any) -> bool:
        full = os.path.realpath(os.fsdecode(path))
        return any(full.startswith(folder + os.sep) for folder in alone_in)

    def hidden_name(name: str) -> bool:
        if any(fnmatch.fnmatchcase(name, p) for p in hidden):
            return True
        try:
            info = os.lstat(os.path.join(root, name))
        except OSError:
            return False
        return unshown.get(name) == (info.st_dev, info.st_ino)

    # The folders the sandbox binds back writable for an agent CLI, by the folder each one is.
    with sandbox_writes.serving_tools():
        bound = {path: _inode(path) for path in json.loads(sandbox_writes.linux_launch())[0]}
    record = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)

    def entry(path: Any) -> tuple[str, bool] | None:
        """The top-level entry *path* is or is under, and whether it is that entry itself."""
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        if not isinstance(path, (str, os.PathLike)):
            return None
        full = os.path.realpath(os.fspath(path))
        if full == root or not full.startswith(root + os.sep):
            return None
        rest = full[len(root) + 1 :]
        name = rest.split(os.sep, 1)[0]
        return name, rest == name

    def still_bound(path: Any) -> bool:
        full = os.path.realpath(os.fsdecode(path))
        held = [folder for folder in bound if full.startswith(folder + os.sep)]
        return bool(held) and all(_inode(folder) == bound[folder] for folder in held)

    def refuse(event: str, path: Any, code: int = errno.EROFS) -> None:
        line = json.dumps({"event": event, "path": os.fsdecode(path)}) + "\n"
        os.write(record, line.encode())
        raise OSError(code, os.strerror(code), os.fsdecode(path))

    def hook(event: str, args: tuple[Any, ...]) -> None:
        if event == "open":
            path, _mode, flags = (*args, None, None)[:3]
            # Only a path that may be in the home is worked out for a read: every import opens.
            if isinstance(path, (str, bytes, os.PathLike)) and (
                not os.path.isabs(os.fsdecode(path))
                or any(stem in os.fsdecode(path) for stem in stems)
                or root in os.path.realpath(os.fsdecode(path))
            ):
                where = entry(path)
                if where is not None and hidden_name(where[0]) and not in_own_spool(path):
                    refuse(event, path, errno.EACCES)
                if (
                    in_a_folder_shown_alone(path)
                    and os.path.realpath(os.fsdecode(path)) not in shown_alone
                ):
                    refuse(event, path, errno.EACCES)
            if not isinstance(flags, int) or not flags & _WRITES:
                return
            where = entry(path)
            if where is not None and where[0] == AUDIT_SPOOL:
                if not in_own_spool(path):
                    refuse(event, path)
                return
            if where is not None and not still_bound(path):
                refuse(event, path)
            return
        positions = _NAMING.get(event)
        if positions is None:
            return
        for position in positions:
            path = args[position] if position < len(args) else None
            where = entry(path)
            if where is None:
                continue
            name, itself = where
            # A folder shown with a few files alone in it: nothing in it is made, renamed or
            # removed, those files included (each is a mount point).
            if in_a_folder_shown_alone(path):
                refuse(event, path)
            if name == AUDIT_SPOOL and not itself:
                # The launch's own folder is there: the kernel answers a mkdir of it (EEXIST).
                its_own = event == "os.mkdir" and os.path.realpath(os.fsdecode(path)) == own_spool
                if not its_own and not in_own_spool(path):
                    refuse(event, path)
                continue
            if event == "os.mkdir" and os.path.lexists(os.fsdecode(path)):
                continue  # the kernel answers a folder that is there as there (EEXIST)
            if itself or not still_bound(path):
                refuse(event, path)

    sys.addaudithook(hook)


if __name__ == "sitecustomize" and os.environ.get(HOME_VARIABLE):
    _install(os.environ[HOME_VARIABLE], os.environ[LOG_VARIABLE])
