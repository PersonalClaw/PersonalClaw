# closest: tests/test_update_checks_follow_the_setting.py; not extended: it sets the time itself
"""No test starts an automatic update check unless it set one up.

🔴 Red before: ``GET /api/status`` starts an automatic update check in the background whenever one
is due, and the update module starts its ``_last_update_check`` at 0.0, "never checked". So the
first status read in a worker reached GitHub, whichever test made it. On CI the port guard refused
the connection and failed ``tests/test_one_yolo_switch.py``'s status test at teardown, in its
shard and alone; the test's other case, run after that read, passed.

``tests/conftest.py`` now starts every test with no automatic check due
(``_no_update_check_is_due_unless_the_test_says_so``), and loads the module with none due wherever
it is first loaded (``_LoadsWithNoUpdateCheckDue``). A test that wants a due check sets
``_last_update_check`` itself.
"""

from __future__ import annotations

import asyncio
import importlib.machinery
import importlib.util
import math
import sys
import time
import types
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from personalclaw import self_update
from personalclaw.config.loader import AppConfig
from personalclaw.dashboard import handlers_system
from personalclaw.dashboard.handlers import updates
from personalclaw.dashboard.state import DashboardState

pytestmark = pytest.mark.quick


def _checks_started(monkeypatch) -> list[bool]:
    """Each update check started from here on, as its ``asked``; none of them reaches out."""
    started: list[bool] = []

    async def recorded(*, asked: bool, at_start: bool = False) -> dict[str, object]:
        started.append(asked)
        return {}

    monkeypatch.setattr(updates, "update_status", recorded)
    return started


async def _read_the_real_status() -> None:
    """The real ``GET /api/status`` handler, then a few turns of the loop for what it started."""
    state = DashboardState(
        sessions=MagicMock(count=0),
        start_time=time.time(),
        subagents=MagicMock(count=0),
        context_builder=None,
    )
    state._owner_hash = "test-hash"
    app = web.Application()
    app["state"] = state
    request = make_mocked_request("GET", "/api/status", app=app)
    request["user"] = "tester"
    await handlers_system.api_status(request)
    for _ in range(3):
        await asyncio.sleep(0)


def _a_fresh_copy(finders) -> types.ModuleType:
    """The update module loaded again by the first of *finders* that finds it, as an import
    would, kept out of ``sys.modules``."""
    package = sys.modules["personalclaw.dashboard.handlers"]
    for finder in finders:
        find = getattr(finder, "find_spec", None)
        spec = find(updates.__name__, package.__path__) if find else None
        if spec is not None:
            break
    else:
        raise AssertionError(f"no finder finds {updates.__name__}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_status_read_starts_no_update_check_in_a_test_that_set_none_up(monkeypatch):
    """🔴 Red before: a status read with automatic checks on started one in the background."""
    assert self_update.may_check_for_updates(asked=False), "premise: automatic checks are on"
    assert updates._last_update_check == math.inf
    assert not updates.automatic_check_due()
    started = _checks_started(monkeypatch)

    asyncio.run(_read_the_real_status())

    assert started == []


def test_a_status_read_starts_one_once_the_test_sets_the_last_check_long_ago(monkeypatch):
    """The other side: a test that sets the last check long ago gets its check, so the read
    above would have started one if one were due."""
    monkeypatch.setattr(updates, "_last_update_check", 0.0)
    started = _checks_started(monkeypatch)

    asyncio.run(_read_the_real_status())

    assert started == [False]


def test_the_update_module_loads_with_no_check_due_wherever_it_is_first_loaded():
    """A test that imports the dashboard itself, or pops the module and imports it again, gets
    a copy with no check due."""
    fresh = _a_fresh_copy(sys.meta_path)

    assert fresh is not updates
    assert fresh._last_update_check == math.inf
    assert not fresh._scheduled_check_due(AppConfig.load(), fresh._last_update_check, time.time())


def test_without_the_suites_finder_the_module_loads_with_a_check_due():
    """The hazard the finder takes away: loaded as plain Python loads it, a check is due."""
    plain = _a_fresh_copy([importlib.machinery.PathFinder])

    assert plain._last_update_check == 0.0
    assert plain._scheduled_check_due(AppConfig.load(), plain._last_update_check, time.time())
