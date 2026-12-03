"""Lifecycle-hook honest status: a fire-and-forget action that only LAUNCHED
a background turn records last_status='launched', not 'ok' — matching the
schedule path, so the lifecycle-trigger badge doesn't overstate it as success.
"""

from __future__ import annotations

import asyncio

import pytest

import personalclaw.action_providers as action_providers_mod
from personalclaw.action_providers.base import ActionResult
from personalclaw.hooks import HOOK_EVENT_STOP, ScriptHook, run_script_hook

pytestmark = pytest.mark.quick


class _FakeProvider:
    def __init__(self, result: ActionResult) -> None:
        self._result = result

    async def execute(self, config, ctx, timeout=30):
        return self._result


def _hook() -> ScriptHook:
    return ScriptHook(
        id="h1",
        name="n",
        event=HOOK_EVENT_STOP,
        matcher="",
        provider="run-prompt",
        provider_config={"prompt_id": "x"},
        enabled=True,
        # The owner's yes to what it runs (`triggers.grants`): an ungranted hook is refused before
        # its provider is asked, and these tests are about what a run that happens records.
        capabilities={"providers": ["run-prompt"]},
    )


def _run(result: ActionResult, monkeypatch) -> ScriptHook:
    # run_script_hook does `from personalclaw.action_providers import get_action_provider`
    # at call time, so patch it on that source module.
    monkeypatch.setattr(
        action_providers_mod, "get_action_provider", lambda name: _FakeProvider(result)
    )
    hook = _hook()
    asyncio.run(run_script_hook(hook, "", {"hook_event_name": "Stop"}))
    return hook


def test_launched_outcome_records_launched(monkeypatch):
    hook = _run(ActionResult(success=True, outcome="launched"), monkeypatch)
    assert hook.last_status == "launched"  # NOT "ok"
    assert hook.run_count == 1


def test_plain_success_still_records_ok(monkeypatch):
    hook = _run(ActionResult(success=True, outcome=""), monkeypatch)
    assert hook.last_status == "ok"


def test_failure_records_error(monkeypatch):
    hook = _run(ActionResult(success=False, error="boom"), monkeypatch)
    assert hook.last_status == "error"


def test_ungated_block_records_advisory(monkeypatch):
    """🔴 This `_run` is a bare `run_script_hook` on a `Stop` hook — no gating caller, and no
    block seam on the event either — so exit 2 was only ever a REQUEST to block. It used to record
    `blocked`, the same overstatement the `launched` status fixed. `blocked` is now reserved for the
    fire that honored it; `tests/test_hook_advisory_status.py` pins both sides."""
    hook = _run(ActionResult(success=False, blocked=True), monkeypatch)
    assert hook.last_status == "advisory"
