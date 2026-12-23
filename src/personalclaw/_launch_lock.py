"""Hold a wrapped launch's lock in the security log's spool, then become the launch.

``sandbox._wrapped`` starts every wrapped launch through this file, outside the sandbox. An
interpreter runs it by its path, ``python -I -S _launch_lock.py <lock> <launch> -- <the sandboxed
argv>``. The desktop app has no interpreter, so its bundle runs it as one of its own modules,
``<bundle> -m personalclaw._launch_lock <lock> <launch> -- <the sandboxed argv>``
(``_frozen_child``), and the arguments it reads are the same.

It takes the lock (``<spool>/.locks/<launch>``, which the gateway made and no launch's sandbox
reaches), leaves it open across the exec, names the launch's own folder of the spool in the
environment (``owner_only.AUDIT_SPOOL_LAUNCH_ENV``), and runs the rest in its place. Every process
of the launch then holds the lock, and the system lets it go when the last of them stops, however
it stops: that is how the gateway knows the launch has ended (``sel_intake._end_launch``).

It uses the standard library alone. From an interpreter it runs with ``-I -S``, so nothing beside
this file, nor any setting of the environment, is loaded before the launch runs; the bundle loads
only the code it carries. A lock it cannot take stops the launch.
"""

import fcntl
import os
import sys

#: ``owner_only.AUDIT_SPOOL_LAUNCH_ENV``, written out: this file imports nothing of PersonalClaw's.
_LAUNCH_ENV = "PERSONALCLAW_SEL_SPOOL"


def main(argv: list[str]) -> None:
    if len(argv) < 5 or argv[3] != "--" or not os.path.isabs(argv[4]):
        raise SystemExit("usage: _launch_lock.py <lock> <launch> -- </absolute/program> [args]")
    lock, launch, rest = argv[1], argv[2], argv[4:]
    fd = os.open(lock, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.set_inheritable(fd, True)
    os.execve(rest[0], rest, dict(os.environ, **{_LAUNCH_ENV: launch}))


if __name__ == "__main__":
    main(sys.argv)
