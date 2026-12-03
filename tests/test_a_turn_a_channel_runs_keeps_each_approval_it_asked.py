"""A turn a channel app runs itself keeps each approval it asked, and how it ended, in the log.

A channel that runs a conversation itself (Slack's threads) asks the owner about its calls on its
own prompt, so PersonalClaw's own chat never writes those approvals' rows. The memory passes read a
turn's approval rows to tell her Deny of a change to her memory (``declined_calls``), and give
nothing of such a turn to anything that keeps memory (``own_words.her_turns``). So the channel hands
each approval it asked, as it ended, with its turn (``save_conversation_turn(…, approvals=…)``,
each made by ``approval_answered(event, ended)``): the log keeps them inside the turn, as the
dashboard's own chats keep theirs, and so does the chat the dashboard has open for the
conversation, which rewrites the conversation's file from what it holds.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytestmark = [pytest.mark.security, pytest.mark.quick]

CHANNEL = "slackish"
OWNER = "U0OWNER"
THREAD = "slackish:D0123:1700000000.000100"
WORDS = "Remember that my sister's birthday is May 3."
REPLY = "I asked to save that to memory, and you declined."


@pytest.fixture
def log(tmp_path: Path) -> Any:
    from personalclaw.config.credentials import (
        delete_credential,
        owner_id_credential,
        save_credential,
    )
    from personalclaw.sdk.channel import ConversationLog

    key = owner_id_credential(CHANNEL)
    save_credential(key, OWNER)
    log = ConversationLog(tmp_path / "sessions")
    log.init()
    yield log
    delete_credential(key)


def _key(fill: str) -> str:
    """A credential the mask hides by its shape, assembled at run time so this file holds none."""
    return "-".join(("sk", "ant", "api03", fill * 40))


def _event(
    title: str = "memory_remember", tool_input: Any = None, kind: str = "edit", risk: str = ""
) -> Any:
    """A permission request as a channel's turn gets it from its agent: by default, the core tool
    that keeps something in her memory."""
    return SimpleNamespace(
        title=title,
        tool_input={"content": WORDS} if tool_input is None else tool_input,
        tool_kind=kind,
        request_id="req-1",
        tool_call_id="call-1",
        risk_level=risk,
    )


def _save(log: Any, *answered: Any) -> list[dict]:
    from personalclaw.sdk.channel import save_conversation_turn

    save_conversation_turn(
        log,
        THREAD,
        WORDS,
        REPLY,
        source_thread=THREAD,
        source_user=OWNER,
        source_channel=CHANNEL,
        approvals=answered,
    )
    return log.read_messages(THREAD)


def _shown(rows: list[dict]) -> list[str]:
    """What a memory pass is shown of the conversation's words (``her_turns``)."""
    from personalclaw.own_words import her_turns

    shown = her_turns(rows)
    return [str(r.get("content")) for r in shown if r.get("role") in ("user", "assistant")]


def test_her_deny_of_a_memory_change_keeps_her_turn_from_memory(log) -> None:
    from personalclaw.sdk.channel import approval_answered

    rows = _save(log, approval_answered(_event(), "rejected"))
    roles = [r["role"] for r in rows]
    assert roles == ["user", "permission", "assistant"], "the row is in its turn"
    card = json.loads(rows[1]["cls"])
    assert (rows[1]["content"], card["resolved"], card["request_id"]) == (
        "memory_remember",
        "rejected",
        "req-1",
    )
    assert _shown(rows) == [], "a pass is shown what she refused to keep"


def test_the_same_turn_with_no_approval_kept_is_read_as_hers(log) -> None:
    """The control, and the gap the door closes: saved without its approvals, her Deny is gone."""
    assert _shown(_save(log)) == [WORDS, REPLY]


@pytest.mark.parametrize("ended", ["approved", "expired", "cancelled"])
def test_an_approval_she_did_not_refuse_leaves_her_turn_hers(log, ended: str) -> None:
    from personalclaw.sdk.channel import approval_answered

    rows = _save(log, approval_answered(_event(), ended))
    assert json.loads(rows[1]["cls"])["resolved"] == ended
    assert _shown(rows) == [WORDS, REPLY], f"{ended}: no answer of hers refused anything"


def test_her_deny_of_a_call_that_changes_no_memory_leaves_her_turn_hers(log) -> None:
    from personalclaw.sdk.channel import approval_answered

    shell = approval_answered(_event("bash", {"command": "ls ~/Downloads"}, "execute"), "rejected")
    recall = _event("memory_recall", {"query": "birthday"}, "read", "safe")
    read = approval_answered(recall, "rejected")
    assert _shown(_save(log, shell, read)) == [WORDS, REPLY]


def test_a_deny_among_several_answers_still_keeps_the_turn_from_memory(log) -> None:
    from personalclaw.sdk.channel import approval_answered

    rows = _save(
        log,
        approval_answered(_event("bash", {"command": "date"}, "execute"), "approved"),
        approval_answered(_event(), "rejected"),
    )
    assert [r["role"] for r in rows] == ["user", "permission", "permission", "assistant"]
    assert _shown(rows) == []


def test_only_an_answer_an_approval_ends_with_is_taken(log) -> None:
    from personalclaw.sdk.channel import approval_answered

    for word in ("denied", "reject", "", "trust"):
        with pytest.raises(ValueError, match="how an approval ends"):
            approval_answered(_event(), word)


def test_the_row_keeps_the_call_masked_as_the_dashboards_card_does(log) -> None:
    from personalclaw.sdk.channel import approval_answered

    token = _key("x")
    curl = _event("bash", {"command": f"curl -H 'x-api-key: {token}' x"})
    answered = approval_answered(curl, "rejected")
    rows = _save(log, answered)
    assert token not in rows[1]["cls"] and token not in rows[1]["content"]
    card = json.loads(rows[1]["cls"])
    assert card["is_read_only"] == "" and "curl" in card["tool_input"]
    read = approval_answered(_event("memory_recall", {"query": "x"}, "read", "safe"), "approved")
    assert read.read_only is True
    assert approval_answered(_event(), "approved").read_only is False


def test_the_row_keeps_a_credential_in_the_calls_title_masked(log) -> None:
    """The stored row's title is the card's title, masked as its call is: a credential a title
    carries never reaches the conversation log."""
    from personalclaw.sdk.channel import approval_answered

    token = _key("y")
    titled = _event(f"bash: curl -H 'x-api-key: {token}' x", {"command": "ls"})
    answered = approval_answered(titled, "approved")
    assert token not in answered.title and answered.title.startswith("bash: curl")
    rows = _save(log, answered)
    assert token not in rows[1]["content"], rows[1]
    assert token not in rows[1]["cls"], rows[1]
    assert rows[1]["content"].startswith("bash: curl"), "the title is kept, only masked"


def test_the_chat_the_dashboard_has_open_for_the_conversation_gets_the_rows_too(
    log, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The open chat rewrites the conversation's file from what it holds: the rows it is not
    given would be gone at its next save. Driven through the channel's own save."""
    from personalclaw.dashboard.state import DashboardState
    from personalclaw.inbox_providers import native_source
    from personalclaw.sdk.channel import approval_answered

    appended: list[tuple[str, str, str]] = []
    session = SimpleNamespace(
        key=THREAD,
        append=lambda role, content, cls, broadcast=True, source=None: appended.append(
            (role, content, cls)
        ),
    )
    state = SimpleNamespace(
        _sessions={THREAD: session},
        conversation_log=log,
        _broadcast_chat_message=lambda *a, **k: None,
        push_sessions_update=lambda: None,
    )
    state.take_channel_turn = lambda *a, **k: DashboardState.take_channel_turn(state, *a, **k)
    monkeypatch.setattr(native_source, "get_dashboard_state", lambda: state)
    _save(log, approval_answered(_event(), "rejected"))
    assert [role for role, _c, _k in appended] == ["user", "permission", "assistant"]
    assert json.loads(appended[1][2])["resolved"] == "rejected"


def test_a_channel_app_can_ask_for_it_by_name() -> None:
    from personalclaw.sdk.features import APPROVALS_IN_TURNS, core_has

    assert APPROVALS_IN_TURNS == "approvals-in-turns" and core_has(APPROVALS_IN_TURNS)
