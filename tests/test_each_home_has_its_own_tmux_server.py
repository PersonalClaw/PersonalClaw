"""Each PersonalClaw home has a tmux server of its own.

Persistent terminals and durable workflow workers run in tmux sessions. On ``main`` every tmux
command named one socket, ``-L personalclaw``: one server per MACHINE, in tmux's own folder
(``/tmp/tmux-$UID/personalclaw``), shared by every home on it. A dev gateway on a scratch home
and the owner's real gateway saw, reattached and deleted each other's terminals, a session got
the environment of whichever gateway started the server, and the socket outlived them all.

Now the socket is the home's own, ``<home>/tmux-server/tmux.sock``, resolved when tmux runs; a
home whose path is too long for a socket gets a short name derived from it instead. Uninstalling
the service and wiping a home stop that home's server and remove its socket. A server a gateway
before the socket's folder left at ``<home>/tmux.sock`` is still read and stopped, and never
started again.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import tempfile
from pathlib import Path

import pytest

from personalclaw import tmux_substrate


@pytest.fixture
def short_home():
    """A home whose socket path fits (a pytest tmp_path on macOS is too long for one)."""
    made: list[Path] = []

    def make() -> Path:
        home = Path(tempfile.mkdtemp(prefix="pch-", dir="/tmp")).resolve()
        made.append(home)
        return home

    try:
        yield make
    finally:
        # Every home goes, even when stopping one's server raises: a raise from the first
        # would otherwise leave the others in /tmp.
        failures: list[BaseException] = []
        for home in made:
            try:
                tmux_substrate.kill_server(home)
            except Exception as exc:  # noqa: BLE001 - re-raised below, once every home is gone
                failures.append(exc)
            shutil.rmtree(home, ignore_errors=True)
        if failures:
            raise failures[0]


def _active(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: home)


def _own(home: Path) -> Path:
    return home / tmux_substrate.SOCKET_FOLDER / tmux_substrate.SOCKET_FILENAME


def test_two_homes_address_two_servers_each_inside_its_home(short_home, monkeypatch):
    first, second = short_home(), short_home()

    _active(monkeypatch, first)
    in_first = tmux_substrate._argv("list-sessions")
    _active(monkeypatch, second)
    in_second = tmux_substrate._argv("list-sessions")

    assert in_first == ["tmux", "-S", str(_own(first)), "list-sessions"]
    assert in_second == ["tmux", "-S", str(_own(second)), "list-sessions"]


# closest: test_two_homes_address_two_servers_each_inside_its_home; not extended because it checks the argv, not the socket folder's mode  # noqa: E501
def test_the_socket_folder_is_the_owners_alone_and_made_before_tmux_runs(short_home, monkeypatch):
    """tmux does not make the folder its socket is in, and no one but the owner may list it. A
    second call finds the folder and leaves it."""
    home = short_home()
    _active(monkeypatch, home)

    tmux_substrate._argv("list-sessions")

    folder = home / tmux_substrate.SOCKET_FOLDER
    assert folder.is_dir() and (folder.stat().st_mode & 0o077) == 0
    tmux_substrate.make_socket_folder(home)
    assert folder.is_dir()


def test_a_home_reached_through_a_link_is_the_same_server(short_home, monkeypatch):
    home = short_home()
    link = home.parent / f"{home.name}-link"
    link.symlink_to(home)
    try:
        _active(monkeypatch, link)
        assert tmux_substrate._argv("ls") == ["tmux", "-S", str(_own(home)), "ls"]
    finally:
        link.unlink()


def test_a_home_too_long_for_a_socket_still_gets_a_server_of_its_own(tmp_path, monkeypatch):
    """A socket path has a hard limit (104 bytes on macOS, 108 on Linux, with the NUL)."""
    # tmux's own default folder: the one the tests give tmux can itself be too long for a socket.
    # Only the name is worked out here, no server starts.
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    homes = [tmp_path / ("h" * 60) / ("a" * 60), tmp_path / ("h" * 60) / ("b" * 60)]
    flags = []
    for home in homes:
        home.mkdir(parents=True)
        _active(monkeypatch, home)
        argv = tmux_substrate._argv("ls")
        assert argv[1] == "-L" and argv[2].startswith("pclaw-"), argv
        assert len(os.fsencode(tmux_substrate.socket_path(home))) <= 103
        flags.append(argv[1:3])
    assert flags[0] != flags[1]


def _stale_socket(path: Path) -> None:
    """A socket file with nothing listening, as a server that died leaves it."""
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.close()


def test_stopping_a_homes_server_removes_a_socket_left_by_one_that_died(short_home, monkeypatch):
    home = short_home()
    tmux_substrate.make_socket_folder(home)
    _stale_socket(_own(home))
    _stale_socket(tmux_substrate.earlier_socket_path(home))
    monkeypatch.setenv("PATH", "/nonexistent")  # no tmux to ask: the file alone is the leftover

    tmux_substrate.kill_server(home)

    assert not _own(home).exists()
    assert not tmux_substrate.earlier_socket_path(home).exists()


# closest: test_stopping_a_homes_server_removes_a_socket_left_by_one_that_died; not extended because it stops the server, and this reads the home audit  # noqa: E501
@pytest.mark.parametrize("where", ["folder", "earlier"])
def test_the_homes_socket_is_one_the_home_audit_accounts_for(short_home, where):
    """The Doctor's home audit reports every top-level path that nothing claims or ignores; a
    socket it did not know would turn the health strip coral on every home that ran tmux. The
    socket's folder and the earlier socket are each ignored by name."""
    from personalclaw.durability.inventory import audit_home

    home = short_home()
    if where == "folder":
        tmux_substrate.make_socket_folder(home)
        _stale_socket(_own(home))
    else:
        _stale_socket(tmux_substrate.earlier_socket_path(home))

    result = audit_home(home)

    assert result.unclaimed == [] and result.ignored == 1, result


# closest: test_a_stale_socket_does_not_stop_the_next_server; not extended because it starts a server, and this reads the server list  # noqa: E501
def test_an_earlier_socket_is_read_only_while_it_is_a_socket(short_home, monkeypatch):
    """The server list names ``<home>/tmux.sock`` while a socket is there, and never a file or a
    link standing in its place."""
    home = short_home()
    earlier = tmux_substrate.earlier_socket_path(home)
    assert tmux_substrate._servers(home) == [["-S", str(_own(home))]]

    earlier.write_text("not a socket")
    assert tmux_substrate._servers(home) == [["-S", str(_own(home))]]
    earlier.unlink()

    earlier.symlink_to(home / "elsewhere.sock")
    assert tmux_substrate._servers(home) == [["-S", str(_own(home))]]
    earlier.unlink()

    _stale_socket(earlier)
    assert tmux_substrate._servers(home) == [["-S", str(_own(home))], ["-S", str(earlier)]]


def test_stopping_a_home_that_never_ran_tmux_is_a_no_op(short_home):
    home = short_home()
    tmux_substrate.kill_server(home)
    assert list(home.iterdir()) == []


_REAL_TMUX = pytest.mark.skipif(shutil.which("tmux") is None, reason="needs the tmux binary")


@_REAL_TMUX
def test_a_session_in_one_home_is_invisible_from_another_and_goes_with_its_server(
    short_home, monkeypatch
):
    first, second = short_home(), short_home()
    name = tmux_substrate.durable_session_name("proj", "run", "one-home")

    _active(monkeypatch, first)
    started = asyncio.run(
        tmux_substrate.new_session(name, workspace=str(first), command=["sleep", "60"])
    )
    assert started and tmux_substrate.has_session_sync(name)
    assert _own(first).exists()
    assert not tmux_substrate.earlier_socket_path(first).exists()

    _active(monkeypatch, second)
    assert not tmux_substrate.has_session_sync(name), "another home's server answered"
    assert asyncio.run(tmux_substrate.list_sessions()) == []

    tmux_substrate.kill_server(first)
    _active(monkeypatch, first)
    assert not tmux_substrate.has_session_sync(name)
    assert not _own(first).exists()


@_REAL_TMUX
def test_a_stale_socket_does_not_stop_the_next_server(short_home, monkeypatch):
    home = short_home()
    tmux_substrate.make_socket_folder(home)
    _stale_socket(_own(home))
    _active(monkeypatch, home)
    name = tmux_substrate.durable_session_name("proj", "run", "after-stale")

    assert asyncio.run(
        tmux_substrate.new_session(name, workspace=str(home), command=["sleep", "60"])
    )
    assert tmux_substrate.has_session_sync(name)


# closest: test_a_session_in_one_home_is_invisible_from_another_and_goes_with_its_server; not extended because its server is the home's own, and this one an earlier gateway's  # noqa: E501
@_REAL_TMUX
def test_a_server_an_earlier_gateway_left_is_read_and_stopped_and_never_started(
    short_home, monkeypatch
):
    """A durable step started before the update, on ``<home>/tmux.sock``, is still found, so the
    boot sweep does not read it as gone and start a second copy; a terminal there is reattached
    there, and one that ended after it was found is not made again there; new work goes to the
    home's own server; stopping the home stops both."""
    import subprocess

    home = short_home()
    _active(monkeypatch, home)
    earlier = tmux_substrate.earlier_socket_path(home)
    on_it = ["-S", str(earlier)]
    survivor = tmux_substrate.durable_session_name("proj", "run", "survivor")
    terminal = tmux_substrate.terminal_session_name("t1")
    for name in (survivor, terminal):
        argv = tmux_substrate._argv("new-session", "-d", "-s", name, "sleep", "60", flags=on_it)
        assert subprocess.run(argv, timeout=10).returncode == 0

    assert tmux_substrate.has_session_sync(survivor)
    assert asyncio.run(tmux_substrate.has_session(survivor))
    assert survivor in [n for n, _ in asyncio.run(tmux_substrate.list_sessions())]
    reattach = tmux_substrate.attach_argv(terminal, "/bin/sh")
    assert reattach[1:] == [*on_it, "attach-session", "-t", f"={terminal}"]
    assert tmux_substrate.attach_argv("pclaw-new", "/bin/sh")[1:3] == ["-S", str(_own(home))]
    gone = tmux_substrate._argv("kill-session", "-t", f"={terminal}", flags=on_it)
    assert subprocess.run(gone, timeout=10).returncode == 0
    late = subprocess.run(reattach, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    assert late.returncode != 0
    assert not tmux_substrate.has_session_sync(terminal, servers=[on_it])

    fresh = tmux_substrate.durable_session_name("proj", "run", "fresh")
    assert asyncio.run(
        tmux_substrate.new_session(fresh, workspace=str(home), command=["sleep", "60"])
    )
    asked = tmux_substrate._argv("has-session", "-t", f"={fresh}", flags=on_it)
    assert subprocess.run(asked, timeout=10).returncode != 0, "new work went to the earlier server"
    assert _own(home).exists()

    asyncio.run(tmux_substrate.kill_session(survivor))
    assert not tmux_substrate.has_session_sync(survivor)

    tmux_substrate.kill_server(home)
    assert not earlier.exists() and not _own(home).exists()
