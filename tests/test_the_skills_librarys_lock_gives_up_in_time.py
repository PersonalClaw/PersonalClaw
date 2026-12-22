"""The skills library's lock gives up in time, so a holder that never lets go holds up no writer.

Every writer of the skills library holds its lock (``skills.loader.hold_library``), in the gateway
and in an agent CLI's tool server, whose sandbox shows it that lock. The wait tries the lock
without blocking until a deadline (``loader.LIBRARY_WAIT_SECONDS``) and then raises one named error
(``loader.SkillsLibraryBusy``) without running what it holds, so nothing is written: a write fails,
closed, and a load leaves its repair for a later load and gives what is on disk. A loader that
brings in the skills PersonalClaw ships leaves that for the next one, so the gateway still starts
and a skill tool still loads, and a route whose save meets it answers only that the library is
busy. Each wait here runs in a thread of its own and is bounded, so a wait with no end fails the
test instead of hanging it.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import fcntl
import json
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from personalclaw import concurrency
from personalclaw.durability.home_paths import open_lock
from personalclaw.skills import loader, overlays

pytestmark = [pytest.mark.quick]

#: The deadline the tests set, and how long past it a wait may take before it counts as no end.
_WAIT = 0.5
_MARGIN = 3.0

#: What a person is shown when the library is busy: that alone.
_BUSY = "The skills library is busy. Try again in a moment."

_SKILL = "---\nname: {name}\ndescription: A test skill.\n---\n{body}\n"


class _Holder:
    """The library's lock, held by another open of it, as another process holds it: opened here
    and taken by :meth:`take`, so a test makes what it needs before the lock is held."""

    def __init__(self) -> None:
        self._handle = open_lock(concurrency.lock_path(loader._LIBRARY_LOCK))
        self._held = False
        self.threads: list[threading.Thread] = []

    def take(self) -> None:
        fcntl.flock(self._handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self._held = True

    def let_go(self) -> None:
        if self._held:
            self._held = False
            fcntl.flock(self._handle, fcntl.LOCK_UN)

    def run(self, work: Callable[[], Any], within: float) -> dict[str, Any]:
        """*work* run in a thread of its own, waited for *within* seconds: what it returned
        (``"returned"``) or raised (``"raised"``), how long that took (``"took"``), and whether it
        was still waiting (``"waiting"``)."""
        out: dict[str, Any] = {}

        def run() -> None:
            try:
                out["returned"] = work()
            except BaseException as exc:  # noqa: BLE001 - the test reads what was raised
                out["raised"] = exc
            out["took"] = time.monotonic() - started

        thread = threading.Thread(target=run, daemon=True)
        self.threads.append(thread)
        started = time.monotonic()
        thread.start()
        thread.join(within)
        out["waiting"] = thread.is_alive()
        return out

    def close(self) -> None:
        self.let_go()
        for thread in self.threads:
            thread.join(10)
        self._handle.close()


@pytest.fixture
def holder() -> Iterator[_Holder]:
    """The library's lock, opened from outside the writers for the test to take once its setup is
    made; let go at the end in any case, and each writer the test started waited for, so none is
    left waiting."""
    held = _Holder()
    try:
        yield held
    finally:
        held.close()


@pytest.fixture
def deadline(monkeypatch) -> float:
    """The writers' deadline, short for the test."""
    monkeypatch.setattr(loader, "LIBRARY_WAIT_SECONDS", _WAIT, raising=False)
    return _WAIT


def _gave_up(out: dict[str, Any]) -> None:
    """*out* (``_Holder.run``) ended at the deadline with the named error, whose text is
    :data:`_BUSY`."""
    assert not out["waiting"], "the writer was still waiting past the deadline"
    raised = out.get("raised")
    assert type(raised).__name__ == "SkillsLibraryBusy", out
    assert isinstance(raised, TimeoutError), out
    assert str(raised) == _BUSY, out
    assert out["took"] >= _WAIT, out


def _library(tmp_path) -> loader.SkillsLoader:
    return loader.SkillsLoader(tmp_path / "skills", install_builtins=False)


def _doubled_skill(tmp_path) -> tuple[loader.SkillsLoader, Path, Path]:
    """A library with a skill whose ``SKILL.md`` an earlier save doubled: it holds a copy of the
    refinement applied on top of it. Gives the library, the file and the overlay's file."""
    library = _library(tmp_path)
    assert library.create_skill("doubled", _SKILL.format(name="doubled", body="Steps."))
    overlays.apply_overlay("doubled", description="d", procedure_md="One more step.")
    skill = tmp_path / "skills" / "doubled" / "SKILL.md"
    blocks = [a.block for a in overlays.applied("doubled")]
    skill.write_text(overlays.render(skill.read_text(encoding="utf-8"), blocks), encoding="utf-8")
    path = overlays.overlay_path("doubled")
    assert path is not None
    return library, skill, path


# closest: test_the_single_flight_locks_are_kept_in_the_tests_home (test_an_unchosen_home_holds_every_seams_files.py); not extended because that one places a lock, and this waits on one that is held  # noqa: E501
def test_a_writer_gives_up_on_a_lock_held_past_the_deadline(holder, deadline):
    """A writer gives up at the deadline with the named error, whose text says only that the
    library is busy, and never runs what it holds."""
    entered = threading.Event()

    def hold() -> None:
        with loader.hold_library():
            entered.set()

    holder.take()
    _gave_up(holder.run(hold, deadline + _MARGIN))
    assert not entered.is_set()


# closest: test_a_writer_gives_up_on_a_lock_held_past_the_deadline; not extended because that one holds the lock bare, and this saves a skill under it  # noqa: E501
def test_a_skill_save_writes_nothing_while_the_lock_is_held(holder, deadline, tmp_path):
    """While the lock is held, the save of a skill's ``SKILL.md`` (``SkillsLoader.update_skill``)
    fails, closed: the file is as it was."""
    library = _library(tmp_path)
    assert library.create_skill("kept", _SKILL.format(name="kept", body="First."))
    skill = tmp_path / "skills" / "kept" / "SKILL.md"
    before = skill.read_bytes()
    holder.take()
    out = holder.run(
        lambda: library.update_skill("kept", _SKILL.format(name="kept", body="Second.")),
        deadline + _MARGIN,
    )
    _gave_up(out)
    assert skill.read_bytes() == before


# closest: test_a_skill_save_writes_nothing_while_the_lock_is_held; not extended because that one saves the skill's own file, and this accepts a refinement into its overlay  # noqa: E501
def test_a_refinements_accept_writes_nothing_while_the_lock_is_held(holder, deadline, tmp_path):
    """While the lock is held, the accept of a refinement (``overlays.apply_overlay``) fails,
    closed: no overlay is written."""
    library = _library(tmp_path)
    assert library.create_skill("refined", _SKILL.format(name="refined", body="Steps."))
    path = overlays.overlay_path("refined")
    assert path is not None and not path.exists()
    holder.take()
    out = holder.run(
        lambda: overlays.apply_overlay("refined", description="d", procedure_md="One more step."),
        deadline + _MARGIN,
    )
    _gave_up(out)
    assert not path.exists()


# closest: test_a_skill_save_writes_nothing_while_the_lock_is_held; not extended because that one is a write a person asked for, and a load is no write anyone asked for: it must not fail  # noqa: E501
def test_a_load_gives_what_is_on_disk_while_the_lock_is_held(holder, deadline, tmp_path):
    """The load of a skill whose file an earlier save doubled does not wait past the deadline on
    the repair it writes: it gives up the repair, leaves the file as it is on disk and gives the
    skill's body, each refinement once, as it would have."""
    library = _library(tmp_path)
    assert library.create_skill("doubled", _SKILL.format(name="doubled", body="Steps."))
    overlays.apply_overlay("doubled", description="d", procedure_md="One more step.")
    skill = tmp_path / "skills" / "doubled" / "SKILL.md"
    blocks = [a.block for a in overlays.applied("doubled")]
    own = skill.read_text(encoding="utf-8")
    skill.write_text(overlays.render(own, blocks), encoding="utf-8")
    doubled = skill.read_bytes()
    holder.take()
    out = holder.run(lambda: library.load_skill("doubled"), deadline + _MARGIN)
    assert not out["waiting"], "the load was still waiting past the deadline"
    assert "raised" not in out, out
    assert out["returned"] == overlays.render(own, blocks), out
    assert skill.read_bytes() == doubled


# closest: test_a_load_gives_what_is_on_disk_while_the_lock_is_held; not extended because a load leaves its repair for later, and a revert takes the copies out first or reverts nothing  # noqa: E501
def test_a_revert_whose_repair_finds_the_library_busy_reverts_nothing(monkeypatch, tmp_path):
    """A revert takes the copy of a refinement an earlier save wrote into a ``SKILL.md`` out of
    the file under one hold of the lock, then reverts the overlay under another. With the
    library busy for the first alone, the file must not be left as it is while the overlay is
    reverted, as then the copy stays in the file for good with no overlay left to say what it
    is. The revert fails, closed: the file and the overlay are as they were."""
    library, skill, path = _doubled_skill(tmp_path)
    doubled, overlay = skill.read_bytes(), path.read_bytes()

    class _Busy(contextlib.AbstractContextManager):
        """A hold of the lock that finds the library busy."""

        def __enter__(self) -> None:
            raise loader.SkillsLibraryBusy()

        def __exit__(self, *_: object) -> None:
            return None

    # The file's writer holds the lock through the loader's name; the overlay's through its own.
    monkeypatch.setattr(loader, "hold_library", _Busy)
    with pytest.raises(TimeoutError) as raised:
        library.revert_refinements("doubled")
    assert type(raised.value).__name__ == "SkillsLibraryBusy", raised.value
    assert skill.read_bytes() == doubled
    assert path.read_bytes() == overlay


# closest: test_a_revert_whose_repair_finds_the_library_busy_reverts_nothing; not extended because that one fails on the lock and this one on the file's write  # noqa: E501
def test_a_revert_whose_repair_cannot_write_the_file_reverts_nothing(monkeypatch, tmp_path):
    """With the file's write refused (a full disk, a folder that cannot be written), the revert
    fails, closed: the file and the overlay are as they were. Were the overlay reverted all the
    same, the copy would stay in the file for good."""
    library, skill, path = _doubled_skill(tmp_path)
    doubled, overlay = skill.read_bytes(), path.read_bytes()

    def _refused(*_: object, **__: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    # The file's writer writes through the loader's name; the overlay's change is an unlink.
    monkeypatch.setattr(loader, "atomic_write", _refused)
    with pytest.raises(OSError) as raised:
        library.revert_refinements("doubled")
    assert raised.value.errno == errno.ENOSPC, raised.value
    assert skill.read_bytes() == doubled
    assert path.read_bytes() == overlay


# closest: test_a_writer_gives_up_on_a_lock_held_past_the_deadline; not extended because this is its control, the lock free  # noqa: E501
def test_a_save_with_the_lock_free_is_made(deadline, tmp_path):
    """With no one holding the lock, a save is made as before."""
    library = _library(tmp_path)
    assert library.create_skill("free", _SKILL.format(name="free", body="Steps."))
    assert library.update_skill("free", _SKILL.format(name="free", body="New steps."))
    text = (tmp_path / "skills" / "free" / "SKILL.md").read_text(encoding="utf-8")
    assert "New steps." in text


# closest: test_a_save_with_the_lock_free_is_made; not extended because there the lock is free, and here it is held for less than the deadline  # noqa: E501
def test_a_save_waits_out_a_hold_shorter_than_the_deadline(monkeypatch, tmp_path):
    """A save that finds the lock held for less than the deadline waits for it and is made."""
    monkeypatch.setattr(loader, "LIBRARY_WAIT_SECONDS", 5.0, raising=False)
    library = _library(tmp_path)
    assert library.create_skill("waited", _SKILL.format(name="waited", body="Steps."))
    held = _Holder()
    timer = threading.Timer(0.3, held.let_go)
    try:
        held.take()
        timer.start()
        out = held.run(
            lambda: library.update_skill("waited", _SKILL.format(name="waited", body="After.")),
            5.0 + _MARGIN,
        )
    finally:
        timer.join()
        held.close()
    assert not out["waiting"] and "raised" not in out, out
    assert out["returned"] is True, out
    assert out["took"] >= 0.3, out
    text = (tmp_path / "skills" / "waited" / "SKILL.md").read_text(encoding="utf-8")
    assert "After." in text


# closest: test_a_load_gives_what_is_on_disk_while_the_lock_is_held; not extended because that one loads one skill, and this builds a loader that brings in the skills PersonalClaw ships  # noqa: E501
def test_a_loader_built_while_the_lock_is_held_loads_the_library_as_it_is(
    holder, deadline, tmp_path
):
    """Building a loader that brings in the skills PersonalClaw ships (``shipped.sync``), as the
    gateway's start and every skill tool call do, does not wait past the deadline: it leaves that
    for the next loader, brings in nothing, and loads the library as it is."""
    skills = tmp_path / "skills"
    holder.take()
    out = holder.run(lambda: loader.SkillsLoader(skills), deadline + _MARGIN)
    assert not out["waiting"], "the loader was still waiting past the deadline"
    assert "raised" not in out, out
    assert isinstance(out["returned"], loader.SkillsLoader), out
    assert not skills.exists() or list(skills.rglob("SKILL.md")) == []


# closest: test_a_writer_gives_up_on_a_lock_held_past_the_deadline; not extended because that one reads what the writer raises, and this what a route answers with it  # noqa: E501
def test_a_route_whose_save_finds_the_library_busy_answers_that_alone():
    """The request boundary answers ``409 skills_library_busy`` with the busy sentence alone,
    which names no holder, and any other timeout goes on as before."""
    from aiohttp.test_utils import make_mocked_request

    from personalclaw.dashboard.request_boundary import request_boundary_middleware

    boundary = request_boundary_middleware()

    async def busy(_request: Any) -> Any:
        raise loader.SkillsLibraryBusy()

    async def another(_request: Any) -> Any:
        raise TimeoutError("another wait")

    async def answer(handler: Callable[[Any], Any]) -> Any:
        return await boundary(make_mocked_request("PUT", "/api/skills/kept"), handler)

    response = asyncio.run(answer(busy))
    assert response.status == 409, response.text
    assert json.loads(response.text) == {"error": {"code": "skills_library_busy", "message": _BUSY}}
    with pytest.raises(TimeoutError, match="another wait"):
        asyncio.run(answer(another))
