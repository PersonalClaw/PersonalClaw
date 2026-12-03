"""The three Tier-1 native hook providers (notify / send-message / create-task)
plus the shared template renderer.

Each provider subclasses the ``ActionProvider`` ABC and returns an error *result*
(never raises) on a missing required field; the success path calls the right
in-process API with rendered args. The renderer does ``$EVENT`` / ``$CONTEXT`` /
``$<payload-key>`` substitution and leaves unknown keys verbatim.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from personalclaw.action_providers.base import ActionContext
from personalclaw.action_providers.create_task_provider import CreateTaskActionProvider
from personalclaw.action_providers.notify_provider import NotifyActionProvider
from personalclaw.action_providers.send_message_provider import SendMessageActionProvider
from personalclaw.action_providers.template import render_template

pytestmark = pytest.mark.deep


def _ctx() -> ActionContext:
    return ActionContext(event="Stop", context="all done", payload={"tool_name": "bash"})


# ── bash: $variables resolve as env vars ────────────────────────────────────


def test_bash_payload_vars_resolve_via_env():
    # The advertised schedule $variables ($job_id, $now, $EVENT…) must resolve
    # inside the shell command — exported as env vars (not string-templated,
    # which would be an injection vector via e.g. $last_result content).
    from personalclaw.action_providers.bash_provider import BashActionProvider

    ctx = ActionContext(
        event="schedule:j1",
        context="prev result",
        payload={
            "job_id": "j1",
            "job_name": "pulse",
            "now": "2026-07-11T00:00:00",
            "not-an-identifier": "skipped",
        },
    )
    res = asyncio.run(
        BashActionProvider().execute({"command": 'echo "e=$EVENT id=$job_id at=$now"'}, ctx)
    )
    assert res.success
    assert res.stdout == "e=schedule:j1 id=j1 at=2026-07-11T00:00:00"


def test_bash_honours_the_timeout_in_its_own_action_config():
    """🔴 Measured defect: the config bound was ignored, so a user's timeout did nothing.

    `run-script` has always read `action_config["timeout"]` and preferred it, but `bash` read ONLY
    the `timeout=` parameter. That mattered the moment the fire path stopped passing one: driven
    before the fix, `{"command": "sleep 3", "timeout": 1}` ran the full 3 seconds.
    """
    from personalclaw.action_providers.bash_provider import BashActionProvider

    res = asyncio.run(BashActionProvider().execute({"command": "sleep 3", "timeout": 1}, _ctx()))
    assert not res.success
    assert "Timed out after 1s" == res.error


def test_bash_config_timeout_wins_over_the_callers_default():
    """The caller's value is a FLOOR for actions that declare nothing; an action that declares its
    own bound is the more specific instruction. Same precedence as `run-script`'s
    `zt_timeout or timeout`."""
    from personalclaw.action_providers.bash_provider import BashActionProvider

    res = asyncio.run(
        BashActionProvider().execute({"command": "sleep 3", "timeout": 1}, _ctx(), timeout=600)
    )
    assert "Timed out after 1s" == res.error


def test_bash_falls_back_to_the_callers_timeout_when_the_action_declares_none():
    from personalclaw.action_providers.bash_provider import BashActionProvider

    res = asyncio.run(BashActionProvider().execute({"command": "sleep 3"}, _ctx(), timeout=1))
    assert "Timed out after 1s" == res.error


def test_bash_ignores_a_junk_config_timeout_rather_than_raising():
    """The Triggers UI persists empty optional fields as "", so a non-numeric value is a normal
    input, not a misconfiguration to crash on."""
    from personalclaw.action_providers.bash_provider import BashActionProvider

    res = asyncio.run(
        BashActionProvider().execute({"command": "echo hi", "timeout": "nope"}, _ctx(), timeout=30)
    )
    assert res.success
    assert res.stdout == "hi"


class _TimedProvider:
    """An action provider that records the timeout each run is handed. Its own default is the
    providers' 30s signature default, so a run handed none reads as 30."""

    def __init__(self) -> None:
        self.timeouts: list[int] = []

    async def execute(self, config, ctx, timeout=30):
        self.timeouts.append(timeout)
        return SimpleNamespace(success=True)


def _floor_in_every_name(monkeypatch, floors: dict[str, int], asked: list[str]) -> None:
    """Put a stand-in for `firepath.action_timeout` under every product module name that holds
    it: it records the provider it is asked about and answers from *floors*."""
    from every_name import put_in_every_name

    from personalclaw.triggers.firepath import action_timeout

    def _stand_in(provider_name: str) -> int:
        asked.append(provider_name)
        return floors[provider_name]

    put_in_every_name(monkeypatch, action_timeout, _stand_in)


def test_the_store_fire_path_gives_a_command_the_legacy_mode_default(
    tmp_path, monkeypatch, subtests
):
    """🔴 The other half of the same defect. `_fire_store_trigger` called `execute(config, ctx)`
    with no `timeout=`, so every store-backed bash fire took the 30s SIGNATURE default where the
    legacy dispatcher (gateway.py's `zt_timeout`/mode-default block) allowed a command 300s.

    The floor is `firepath.action_timeout`, shared with the Run button, which passed none either;
    the two providers' own precedence is asserted directly above. Each row fires a granted
    trigger through the gateway's real dispatch, with the action's provider a recorder. The run
    is handed the mode default for its action, and with a stand-in floor under every name that
    holds the shared one, it is handed what the stand-in answers for that action, once.
    """
    from table_rows import row

    import personalclaw.action_providers as AP
    from personalclaw.gateway import GatewayOrchestrator
    from personalclaw.triggers.firepath import action_timeout

    assert action_timeout("bash") == 300
    assert action_timeout("notify") == 30
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    command = ("bash", {"command": "echo hi"})
    notice = ("notify", {"title_template": "done"})
    hook = ("webhook", {"url": "https://example.invalid/hook"})
    rows = [
        ("a command gets a command's 300s", command, None, 300),
        ("a notice gets 30s", notice, None, 30),
        ("a webhook gets 30s", hook, None, 30),
        ("a command gets the shared floor's answer", command, {"bash": 1234}, 1234),
        ("a notice gets the shared floor's answer", notice, {"notify": 7}, 7),
    ]
    for name, (provider_name, config), floors, handed in rows:
        with row(subtests, name=name), monkeypatch.context() as m:
            asked: list[str] = []
            if floors is not None:
                _floor_in_every_name(m, floors, asked)
            provider = _TimedProvider()
            m.setattr(AP, "get_action_provider", lambda _name: provider)
            trigger = SimpleNamespace(
                id=f"clock:{provider_name}",
                kind="clock",
                workflow={"inline": {"provider": provider_name, "config": dict(config)}},
                capabilities={"providers": [provider_name]},
            )
            fire = object.__new__(GatewayOrchestrator)._fire_store_trigger
            asyncio.run(fire(trigger, {"trigger_id": trigger.id, "kind": "clock"}))
            assert provider.timeouts == [handed], f"{name}: {provider.timeouts}"
            if floors is not None:
                assert asked == [provider_name], f"{name}: the floor was asked {asked}"


# ── renderer ──────────────────────────────────────────────────────────────


def test_render_substitutes_event_context_payload():
    out = render_template("[$EVENT] $CONTEXT tool=$tool_name", _ctx())
    assert out == "[Stop] all done tool=bash"


def test_render_unknown_key_left_verbatim():
    assert render_template("$nope stays", _ctx()) == "$nope stays"


def test_render_empty_is_empty():
    assert render_template("", _ctx()) == ""


# ── notify ──────────────────────────────────────────────────────────────────


def test_notify_missing_title_is_error_result():
    res = asyncio.run(NotifyActionProvider().execute({}, _ctx()))
    assert res.success is False and "title_template" in res.error


def test_notify_success_calls_state_notify(monkeypatch):
    calls = []
    fake_state = SimpleNamespace(notify=lambda kind, title, body: calls.append((kind, title, body)))
    import personalclaw.action_providers.notify_provider as mod

    monkeypatch.setattr(mod, "get_action_services", lambda: SimpleNamespace(state=fake_state))
    res = asyncio.run(
        NotifyActionProvider().execute(
            {"title_template": "Done: $CONTEXT", "kind": "success"}, _ctx()
        )
    )
    assert res.success is True
    assert calls == [("success", "Done: all done", "")]


def test_notify_services_unavailable_is_error(monkeypatch):
    import personalclaw.action_providers.notify_provider as mod

    monkeypatch.setattr(mod, "get_action_services", lambda: None)
    res = asyncio.run(NotifyActionProvider().execute({"title_template": "x"}, _ctx()))
    assert res.success is False and "services unavailable" in res.error


# ── create-task ───────────────────────────────────────────────────────────


def test_create_task_missing_title_is_error():
    res = asyncio.run(CreateTaskActionProvider().execute({}, _ctx()))
    assert res.success is False and "title_template" in res.error


def test_create_task_success_calls_registry(monkeypatch):
    captured = {}

    async def fake_create(provider_name="native", **fields):
        captured["provider"] = provider_name
        captured["fields"] = fields
        return SimpleNamespace(id="t-abc")

    import personalclaw.tasks.registry as reg

    monkeypatch.setattr(reg, "create_task", fake_create)
    res = asyncio.run(
        CreateTaskActionProvider().execute(
            {"title_template": "Review $CONTEXT", "priority": "high"}, _ctx()
        )
    )
    assert res.success is True and "t-abc" in res.stdout
    assert captured["fields"]["title"] == "Review all done"
    assert captured["fields"]["priority"] == "high"


def test_create_task_honors_assignee_due_labels(monkeypatch):
    """The executor passes through assignee/due/labels — these must be honored
    (they were readable in code but unconfigurable via the manifest schema until
    it declared them)."""
    captured = {}

    async def fake_create(provider_name="native", **fields):
        captured.update(fields)
        return SimpleNamespace(id="t-xyz")

    import personalclaw.tasks.registry as reg

    monkeypatch.setattr(reg, "create_task", fake_create)
    res = asyncio.run(
        CreateTaskActionProvider().execute(
            {
                "title_template": "T",
                "assignee": "kay",
                "due": "2026-07-31",
                "labels": ["follow-up", "auto"],
            },
            _ctx(),
        )
    )
    assert res.success is True
    assert captured["assignee"] == "kay"
    assert captured["due"] == "2026-07-31"
    assert captured["labels"] == ["follow-up", "auto"]


def test_create_task_manifest_schema_exposes_every_honored_field():
    """Anti-drift guard: every optional config field the
    create-task executor HONORS must be declared in its manifest settingsSchema,
    or that field is silently unconfigurable via the hook config UI. This locks the
    schema↔executor contract so a future executor field can't drift unexposed.

    Reads the REPO-SOURCE manifest (the committed source of truth), not the installed
    copy under ~/.personalclaw/apps — native apps are installed copies, so a source
    edit only reaches an install on re-install/restart; the contract lives in source."""
    import json
    from pathlib import Path

    import personalclaw

    src_manifest = (
        Path(personalclaw.__file__).resolve().parent
        / "apps"
        / "native"
        / "create-task-action"
        / "app.json"
    )
    schema = json.loads(src_manifest.read_text())["providers"][0]["settingsSchema"]
    schema_fields = set(schema.get("properties", {}))
    # The full set the executor reads from action_config (title/body are templated).
    honored = {
        "title_template",
        "body_template",
        "provider",
        "priority",
        "project",
        "assignee",
        "due",
        "labels",
    }
    missing = honored - schema_fields
    assert not missing, f"executor honors {sorted(missing)} but the schema doesn't expose them"


# ── send-message ──────────────────────────────────────────────────────────


def test_send_message_missing_text_is_error():
    res = asyncio.run(SendMessageActionProvider().execute({}, _ctx()))
    assert res.success is False and "text_template" in res.error


def test_send_message_no_channel_falls_back_to_notify(monkeypatch):
    notified = []
    fake_state = SimpleNamespace(
        channel_delivery=None,
        notify=lambda kind, title, body: notified.append((kind, title, body)),
    )
    import personalclaw.action_providers.send_message_provider as mod

    monkeypatch.setattr(mod, "get_action_services", lambda: SimpleNamespace(state=fake_state))
    res = asyncio.run(
        SendMessageActionProvider().execute({"text_template": "ping $CONTEXT"}, _ctx())
    )
    assert res.success is True
    assert notified and notified[0][2] == "ping all done"


# ── lifecycle-trigger provider allowlist (validation) ──


def test_hook_provider_allowlist_includes_all_action_providers():
    """The lifecycle-trigger create schema must accept every registered action
    provider — incl. run-prompt/run-script — so a lifecycle trigger can run anything
    a schedule trigger can (the UI offers them; the backend must not reject them).
    Regression for the hardcoded allowlist that omitted them.

    `run-workflow` left both places while workflows were rebuilt and came back to both
    in one change, provider + allowlist entry together. The
    registered-minus-allowed check below is what actually holds the invariant — it
    catches a provider in one set and not the other, which is the real bug."""
    from personalclaw.action_providers.registry import (
        _ensure_default_providers_registered,
        list_action_providers,
    )
    from personalclaw.validation import ALLOWED_HOOK_PROVIDERS

    _ensure_default_providers_registered()
    registered = set(list_action_providers())
    missing = registered - set(ALLOWED_HOOK_PROVIDERS)
    assert not missing, f"action providers not accepted by lifecycle triggers: {missing}"
    # Explicitly pin the run-prompt provider.
    assert {"run-prompt"} <= set(ALLOWED_HOOK_PROVIDERS)
    # And the converse: nothing may sit in the allowlist without being registered,
    # or a trigger validates, saves, and then fails at dispatch time.
    assert "run-workflow" not in set(ALLOWED_HOOK_PROVIDERS) or "run-workflow" in registered
