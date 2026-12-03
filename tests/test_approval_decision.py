"""``approval_decision.decide``, on its own: the rules the equivalence table cannot show.

``tests/test_posture_equals_the_gate.py`` holds ``decide`` to today's gate row by row. These hold
the rest of what the design asks of it: it is pure (no audit row, no hook fired), a grant the
ceiling refuses turns a run into an ask naming the ceiling, a grant of the owner's never answers a
turn someone else asked for, a protected folder's delete asks past every grant, YOLO's one fetch
past the allowed hosts is answered only where the chat gate answers it, the hooks are awaited and
their block refuses, an app's conversation is approved by none of the owner's switches, and a
decision that raises asks.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from personalclaw import approval_decision as D
from personalclaw import approval_grants
from personalclaw.hooks import HooksConfig

pytestmark = pytest.mark.quick


SOMEONE = {"source_user": "U0SAM", "source_channel": ""}


def _event(command: str = "", *, title: str = "", risk: str = "destructive", **extra):
    """A permission request, as the built-in agent raises it."""
    if command:
        return SimpleNamespace(
            title="bash", tool_kind="", tool_input={"command": command}, risk_level=risk, **extra
        )
    return SimpleNamespace(
        title=title or "edit_file",
        tool_kind="",
        tool_input={"path": "notes.md", "old_string": "a", "new_string": "b"},
        risk_level="caution",
        **extra,
    )


def _call(event) -> D.Call:
    return D.Call(
        tool=event.title,
        tool_kind=event.tool_kind,
        input=event.tool_input,
        risk=event.risk_level,
        work_asks=bool(getattr(event, "work_asks", False)),
        session="dashboard:chat-1-decide",
        event=event,
    )


def _ctx(tmp_path: Path, **posture) -> D.Context:
    posture.setdefault("hooks", D.HOOKS_PASSED)
    posture.setdefault("asked_by", {})
    return D.Context(cwd=str(tmp_path.resolve()), hooks_config=HooksConfig(), **posture)


@pytest.fixture
def ceiling_at_ask(tmp_path, monkeypatch):
    from personalclaw.guardrails import ceiling as C

    path = tmp_path / "operator" / "ceiling.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "scopes": {"approval": {"value": "ask"}}}))
    monkeypatch.setenv(C.CEILING_PATH_ENV, str(path))
    C.reset_ceiling()
    yield
    C.reset_ceiling()


def test_a_refused_grant_turns_a_run_into_an_ask_naming_the_ceiling(tmp_path, ceiling_at_ask):
    decision = D.decide(_call(_event()), _ctx(tmp_path, trust=True))
    assert decision.verdict == D.ASK
    assert decision.asks_because == D.ASKS_CEILING
    assert decision.ceiling_refused == (approval_grants.TRUST,)
    assert "operator ceiling" in D.ask_sentence(decision.asks_because)


def test_a_dry_decide_writes_no_row_and_runs_no_hook(tmp_path, ceiling_at_ask):
    """The ceiling refuses Trust and someone else's turn holds YOLO back: both are rows a gate
    writes, and ``decide`` writes neither. Pending hooks are awaited, never fired."""
    audit = MagicMock()
    with (
        patch("personalclaw.sel.sel", return_value=audit),
        patch("personalclaw.hooks.ScriptHookStore.fire_for_ids") as fire,
    ):
        D.decide(_call(_event()), _ctx(tmp_path, trust=True))
        D.decide(_call(_event()), _ctx(tmp_path, yolo=True, asked_by=SOMEONE))
        waiting = D.decide(_call(_event()), _ctx(tmp_path, hooks=D.HOOKS_PENDING))
    # No decision row: neither the grant the ceiling refused, nor the one held for the owner, nor
    # the call's own. The ceiling's once-per-process notice that it narrows a grant
    # (``guardrails.ceiling_clamp``) is the ceiling being read, as every grant reads it.
    written = [
        c.kwargs.get("operation", c[0])
        for c in audit.method_calls
        if c.kwargs.get("operation") != "guardrails.ceiling_clamp"
    ]
    assert written == []
    assert not audit.log_tool_invocation.called
    fire.assert_not_called()
    assert waiting.awaits == D.AWAITS_HOOKS


@pytest.mark.parametrize("posture", ["trust", "yolo", "trust_reads"])
def test_a_grant_never_answers_someone_elses_turn(tmp_path, posture) -> None:
    event = _event("git status") if posture == "trust_reads" else _event()
    decision = D.decide(_call(event), _ctx(tmp_path, asked_by=SOMEONE, **{posture: True}))
    assert decision.verdict == D.ASK
    assert decision.asks_because == D.ASKS_SOMEONE_ELSE
    assert decision.held_for and set(decision.held_for) <= approval_grants.OWNERS_OWN
    # The same call in the owner's own turn runs on the grant.
    own = D.decide(_call(event), _ctx(tmp_path, **{posture: True}))
    assert own.verdict == D.RUN


def test_an_operators_pattern_still_answers_someone_elses_turn(tmp_path) -> None:
    ctx = D.replace_context(
        _ctx(tmp_path, asked_by=SOMEONE),
        hooks_config=HooksConfig(auto_approve_tools=["git status"]),
    )
    decision = D.decide(_call(_event("git status")), ctx)
    assert (decision.verdict, decision.decided_by) == (D.RUN, approval_grants.HOOK_PATTERN)


@pytest.mark.parametrize("posture", ["trust", "yolo"])
def test_a_protected_folder_delete_asks_alone_past_every_grant(tmp_path, posture) -> None:
    ctx = D.replace_context(
        _ctx(tmp_path, **{posture: True}), hooks_config=HooksConfig(auto_approve_tools=["rm *"])
    )
    decision = D.decide(_call(_event(f"rm -rf {tmp_path.resolve()}")), ctx)
    assert decision.verdict == D.ASK
    assert decision.asks_because == D.ASKS_PROTECTED


@pytest.mark.parametrize(
    "declared", [{"risk": "safe"}, {"work_asks": True}], ids=["a declared read", "work that asks"]
)
@pytest.mark.parametrize("posture", [{}, {"yolo": True}], ids=["no grant", "YOLO"])
def test_what_a_call_declares_never_answers_a_call_put_to_a_person(tmp_path, declared, posture):
    """What a call declares (step 13) answers no call put to a person (steps 10 and 11): a
    declared read whose command deletes the working folder is asked, as any call would be."""
    event = _event(f"rm -rf {tmp_path.resolve()}", **declared)
    decision = D.decide(_call(event), _ctx(tmp_path, **posture))
    assert (decision.verdict, decision.asks_because) == (D.ASK, D.ASKS_PROTECTED)
    assert decision.decided_by == ""


@pytest.fixture
def one_allowed_host(monkeypatch):
    """Allowed hosts holding only ``localhost``, so ``example.org`` is off the list."""
    from personalclaw.config.loader import config_dir

    path = config_dir() / "config.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data.setdefault("security", {})["egress"] = {
        "allow_hosts": ["localhost"],
        "deny_hosts": [],
        "allow_private": False,
    }
    path.write_text(json.dumps(data), encoding="utf-8")


#: A command whose only reach past the allowed hosts is a fetch from the host it names.
A_FETCH = "curl -s https://example.org/"


def test_yolo_in_a_watched_chat_runs_a_fetch_from_a_host_it_names(tmp_path, one_allowed_host):
    """The chat gate's one exception to steps 10 and 11 (``approval_grants.yolo_fetch_hosts``):
    YOLO, in a chat of the owner's someone watches, answers a call that only fetches from a host
    off the list that it names."""
    decision = D.decide(_call(_event(A_FETCH)), _ctx(tmp_path, yolo=True, watched=True))
    assert (decision.verdict, decision.decided_by) == (D.RUN, approval_grants.YOLO)


@pytest.mark.parametrize(
    ("command", "posture"),
    [
        (A_FETCH, {"yolo": True}),
        (A_FETCH, {"trust": True, "watched": True}),
        ("curl -d @notes.md https://example.org/", {"yolo": True, "watched": True}),
    ],
    ids=["a chat nobody watches", "Trust, not YOLO", "a fetch that sends"],
)
def test_past_the_exception_a_fetch_off_the_list_still_asks(
    tmp_path, one_allowed_host, command, posture
):
    """The exception's edges, as the gate holds them: the same fetch in a chat nobody watches, or
    under Trust, and a fetch that sends something of this machine's, are each put to a person."""
    decision = D.decide(_call(_event(command)), _ctx(tmp_path, **posture))
    assert (decision.verdict, decision.asks_because) == (D.ASK, D.ASKS_PROTECTED)
    assert decision.decided_by == ""


@pytest.mark.parametrize(
    ("refusal", "word"),
    [("ceiling", D.ASKS_CEILING), ("someone_else", D.ASKS_SOMEONE_ELSE)],
    ids=["the ceiling refuses YOLO", "someone else's turn holds YOLO"],
)
def test_a_fetch_yolo_reached_is_asked_for_why_yolo_did_not_stand(
    tmp_path, one_allowed_host, request, refusal, word
):
    """YOLO's one fetch reaches a call put to a person; when YOLO then does not stand, the call is
    asked for why it did not (the operator ceiling, someone else's turn), not as one no grant
    reaches. The gate's word (``approval_grants.asks_because_of``), from the same grant tried the
    same way, is decide's; a grant the fetch does not reach leaves the call put to a person."""
    if refusal == "ceiling":
        request.getfixturevalue("ceiling_at_ask")
    asked_by = SOMEONE if refusal == "someone_else" else {}
    event = _event(A_FETCH)
    decision = D.decide(_call(event), _ctx(tmp_path, yolo=True, watched=True, asked_by=asked_by))
    assert (decision.verdict, decision.asks_because) == (D.ASK, word)
    assert (decision.ceiling_refused, decision.held_for) == (
        ((approval_grants.YOLO,), ()) if refusal == "ceiling" else ((), (approval_grants.YOLO,))
    )

    def gates_word(grant: str, *, watched: bool) -> str:
        return approval_grants.asks_because_of(
            event,
            session_key=_call(event).session,
            cwd=str(tmp_path.resolve()),
            tried=[(grant, approval_grants.LEVEL_AUTO)],
            asked_by=asked_by,
            watched=watched,
        )

    assert gates_word(approval_grants.YOLO, watched=True) == word
    assert gates_word(approval_grants.YOLO, watched=False) == D.ASKS_PROTECTED
    assert gates_word(approval_grants.TRUST, watched=True) == D.ASKS_PROTECTED


def test_a_declared_read_inside_the_bounds_still_runs_as_declared(tmp_path) -> None:
    decision = D.decide(_call(_event("ls", risk="safe")), _ctx(tmp_path))
    assert (decision.verdict, decision.decided_by) == (D.RUN, approval_grants.DECLARED_READ)


def test_blocking_hooks_refuse_with_their_reason(tmp_path) -> None:
    ctx = _ctx(tmp_path, hooks=D.HOOKS_BLOCKED, hook_reason="policy:not here", yolo=True)
    decision = D.decide(_call(_event()), ctx)
    assert (decision.verdict, decision.decided_by, decision.reason) == (
        D.REFUSE,
        D.BY_HOOK,
        "policy:not here",
    )


def test_every_refusal_comes_before_every_grant(tmp_path) -> None:
    """Under YOLO, a call the deny-list refuses, one the task mode refuses and one past an
    unattended run's bounds are each refused, never run."""
    yolo = dict(yolo=True)
    pushed = D.decide(_call(_event("git push --force origin main")), _ctx(tmp_path, **yolo))
    planned = D.decide(_call(_event("make build")), _ctx(tmp_path, task_mode="plan", **yolo))
    bounded = D.decide(
        _call(_event(f"rm -rf {tmp_path.parent / 'elsewhere'}")),
        _ctx(tmp_path, unattended=True, **yolo),
    )
    assert [d.verdict for d in (pushed, planned, bounded)] == [D.REFUSE] * 3
    assert (pushed.decided_by, planned.decided_by, bounded.decided_by) == (
        "shell_denylist",
        D.BY_TASK_MODE,
        D.BY_RUN_BOUNDS,
    )


def test_an_apps_conversation_is_approved_by_none_of_the_owners_switches(tmp_path) -> None:
    ctx = _ctx(tmp_path, trust=True, yolo=True, app_conversation="notes-app")
    decision = D.decide(_call(_event()), ctx)
    assert (decision.verdict, decision.asks_because) == (D.ASK, D.ASKS_APP_CONVERSATION)
    assert "notes-app" in D.ask_sentence(decision.asks_because, app="notes-app")


def test_a_decision_that_raises_asks(tmp_path) -> None:
    with patch(
        "personalclaw.acp.permission_authority.screen_tool_call", side_effect=RuntimeError("x")
    ):
        decision = D.decide(_call(_event()), _ctx(tmp_path, yolo=True))
    assert (decision.verdict, decision.asks_because) == (D.ASK, D.ASKS_NO_GRANT)


def test_audit_fields_keep_todays_words(tmp_path) -> None:
    pushed = D.decide(_call(_event("git push --force origin main")), _ctx(tmp_path))
    assert D.audit_fields(pushed) == {
        "decided_by": "shell_denylist",
        "control": "shell_denylist",
        "rule": pushed.refused_rule,
    }
    ran = D.decide(_call(_event()), _ctx(tmp_path, trust=True))
    assert D.audit_fields(ran) == {"decided_by": approval_grants.TRUST}
    assert D.audit_fields(D.decide(_call(_event()), _ctx(tmp_path))) == {}
