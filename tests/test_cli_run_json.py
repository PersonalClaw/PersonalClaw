"""``personalclaw run --format json`` prints one typed result on every path (#4010).

The result is ``run_result.RunResult``, read from the turn's own document (``GET
…/turns/{message_id}``): the reply's text, how the turn ended as one closed word (``ending``),
the calls a gate refused with the gate's word, the errors with their codes, the usage. 🔴 Before,
the run printed ``{result, outcome, turns, tool_calls, tokens}``, nothing at all when its setup
failed, read a completed call whose output said "denied" as refused, and exited 1 when no gateway
could be reached, as it did for a turn that failed.

The gateway is a stand-in: the run's requests are answered by :func:`_gateway`, and its turn's
frames by a scripted ``_consume``.
"""

from __future__ import annotations

import dataclasses
import json
import signal
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest

from personalclaw import cli_run, home_gateway, run_result, turns

pytestmark = pytest.mark.quick


#: The fields of a result, all of them always there (shared contracts §3.9).
FIELDS = {
    "format_version",
    "session",
    "message_id",
    "outcome",
    "ending",
    "steps",
    "duration_ms",
    "usage",
    "usage_with_helpers",
    "refused",
    "errors",
    "text",
    "structured",
    "helpers",
}
_AT = "2026-11-25T10:00:00+00:00"


def _args(*, fmt: str = "json", allow: bool = False, timeout: float = 5.0):
    import argparse

    return argparse.Namespace(
        prompt="check the repo",
        format=fmt,
        agent="",
        model="",
        session="",
        cwd="",
        allow=allow,
        timeout=timeout,
        port=1,
    )


def _part(
    state: str, *, call: str = "c1", tool: str = "write_file", **facts: Any
) -> turns.ToolPart:
    made = turns.ToolPart(id=f"p_{call}", at=_AT, updated_at=_AT, tool_call_id=call, tool=tool)
    if state == "refused":
        return turns.advance(made, "refused", now=_AT, **facts)
    return turns.advance(turns.advance(made, "running", now=_AT), state, now=_AT, **facts)


def _document(
    outcome: str = "complete",
    *parts: turns.Part,
    text: str = "Done.",
    telemetry: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A settled turn's document, as ``dashboard.chat_turns`` answers it."""
    reply = turns.Message(
        id="msg_reply",
        session="inbound:cli:x",
        role="assistant",
        ts=_AT,
        parts=(*parts, turns.TextPart(id="p_text", at=_AT, updated_at=_AT, text=text)),
        parent_id="msg_start",
        attempt=1,
        shown=True,
        settled_at=_AT,
        outcome=outcome,  # type: ignore[arg-type]
        facts=turns.MessageFacts(turn_telemetry=telemetry),
    )
    return {
        "state": "settled",
        "outcome": outcome,
        "reply": reply.to_dict(),
        "attempts": 1,
        "usage": None,
        "error": error,
        "run_state": None,
    }


def _gateway(monkeypatch, document: dict[str, Any] | None, *, refuse: str = "") -> list[str]:
    """This home's gateway runs and answers the run's requests: its setup with ``{}``, its turn's
    document with *document* (by the run's message id), and the request whose path holds *refuse*
    with a refusal. Returns the paths asked, in order."""
    asked: list[str] = []

    def reach(port=None):
        return home_gateway.HomeGateway(home=Path("/home/user/.personalclaw"), port=1, pid=0)

    def api(port, token, path, body=None):
        asked.append(path)
        if refuse and refuse in path:
            raise cli_run.RouteRefused(
                f"{path} failed: HTTP 400",
                status=400,
                reason="That name is another kind of session's, so no chat was made.",
                code="chat_name_refused",
            )
        if "/turns/" in path:
            if document is None:
                raise cli_run.RunError(f"{path} failed: connection refused")
            session, message_id = (unquote(p) for p in path.split("/")[4:7:2])
            return {**document, "session": session, "message_id": message_id}
        return {}

    monkeypatch.setattr(home_gateway, "reach", reach)
    monkeypatch.setattr(cli_run, "mint_local_token", lambda *a, **k: "tok")
    monkeypatch.setattr(cli_run, "_api", api)
    return asked


def _turn(monkeypatch, outcome: str = "complete", *chunks: str, ending: Any = None) -> None:
    """The run's turn streams *chunks* and ends *outcome*, or the run stops it (*ending*)."""

    async def consume(port, token, collector, prompt, timeout):
        key = collector.session_key
        for chunk in chunks:
            collector.feed({"type": "chat_chunk", "data": {"session": key, "content": chunk}})
        if ending is None:
            collector.feed({"type": "chat_done", "data": {"session": key, "outcome": outcome}})
        return ending

    monkeypatch.setattr(cli_run, "_consume", consume)


def _printed(capsys) -> tuple[dict[str, Any], str]:
    out, err = capsys.readouterr()
    return json.loads(out), err


def test_run_json_prints_the_result(monkeypatch, capsys) -> None:
    telemetry = {"input_tokens": 120, "output_tokens": 30, "cost_usd": 0.01, "priced": True}
    _gateway(monkeypatch, _document("complete", telemetry={**telemetry, "steps": 2}))
    _turn(monkeypatch, "complete", "Done.")
    assert cli_run._run_one(_args()) == 0
    doc, _ = _printed(capsys)
    assert set(doc) == FIELDS, sorted(set(doc) ^ FIELDS)
    assert (doc["format_version"], doc["ending"], doc["outcome"]) == (1, "answered", "complete")
    assert doc["text"] == "Done." and doc["message_id"].startswith("msg_")
    assert doc["session"].startswith(cli_run.CLI_SESSION_PREFIX)
    assert doc["steps"] == 2
    assert doc["usage"]["input_tokens"] == 120 and doc["usage"]["cost_usd"] == 0.01
    assert doc["usage_with_helpers"] == doc["usage"]
    assert (doc["refused"], doc["errors"], doc["helpers"], doc["structured"]) == ([], [], [], None)
    for old in ("result", "turns", "tool_calls", "tokens"):
        assert old not in doc, f"the old field {old!r} is gone"


def test_the_run_reads_the_document_of_its_own_turn(monkeypatch, capsys) -> None:
    """By the id the run named its message with when it sent it."""
    asked = _gateway(monkeypatch, _document())
    _turn(monkeypatch)
    cli_run._run_one(_args())
    doc, _ = _printed(capsys)
    (path,) = [p for p in asked if "/turns/" in p]
    assert path.endswith(f"/turns/{doc['message_id']}"), path


def test_a_completed_call_whose_output_says_denied_is_not_refused(monkeypatch, capsys) -> None:
    """🔴 Before: a call whose output contained "denied" was marked as refused."""
    said = turns.ToolResult(text="Access denied for user 'bob': no rows matched.")
    _gateway(monkeypatch, _document("complete", _part("completed", result=said)))
    _turn(monkeypatch)
    assert cli_run._run_one(_args()) == 0
    doc, _ = _printed(capsys)
    assert doc["refused"] == []


def test_a_refused_call_is_listed_from_its_part(monkeypatch, capsys) -> None:
    refused = _part("refused", refused_by="task_mode", refused_rule="the chat's task mode is Ask")
    _gateway(monkeypatch, _document("complete", refused, _part("completed", call="c2")))
    _turn(monkeypatch)
    cli_run._run_one(_args())
    doc, _ = _printed(capsys)
    assert doc["refused"] == [
        {
            "tool_call_id": "c1",
            "tool": "write_file",
            "refused_by": "task_mode",
            "refused_rule": "the chat's task mode is Ask",
        }
    ]


def test_an_interrupted_turn_ends_gateway_interrupted_and_exits_1(monkeypatch, capsys) -> None:
    """A restart cut the turn off. The run says so, does not send the turn again, and says what
    became of its work: a write that completed is left for review."""
    _gateway(monkeypatch, _document("interrupted", _part("completed"), text="Half"))
    _turn(monkeypatch, "interrupted")
    assert cli_run._run_one(_args()) == 1
    doc, err = _printed(capsys)
    assert doc["ending"] == "gateway_interrupted"
    assert (
        "this run does not send the turn again: 1 of its calls may have changed something, so "
        "its work is left for you to review in the chat." in err
    ), err


def test_an_interrupted_turn_that_changed_nothing_says_nothing_repeats(monkeypatch, capsys) -> None:
    """The restart scenario's other half: no call changed anything, so sending it again repeats
    nothing."""
    _gateway(monkeypatch, _document("interrupted", text="Half"))
    _turn(monkeypatch, "interrupted")
    assert cli_run._run_one(_args()) == 1
    _, err = _printed(capsys)
    assert "no call of it changed anything, so sending it again repeats nothing" in err, err


def test_an_answered_turn_exits_0(monkeypatch, capsys) -> None:
    _gateway(monkeypatch, _document())
    _turn(monkeypatch)
    assert cli_run._run_one(_args(fmt="plain")) == run_result.EXIT_ANSWERED
    assert capsys.readouterr().out == "Done.\n"


@pytest.mark.parametrize(
    ("outcome", "ending"),
    [("stopped", "stopped"), ("error", "error")],
)
def test_any_other_ending_exits_1(outcome, ending, monkeypatch, capsys) -> None:
    error = {"code": "turn_failed", "message": "boom", "retryable": True}
    _gateway(monkeypatch, _document(outcome, error=error if outcome == "error" else None))
    _turn(monkeypatch, outcome)
    assert cli_run._run_one(_args()) == run_result.EXIT_OTHER
    doc, _ = _printed(capsys)
    assert doc["ending"] == ending
    if outcome == "error":
        assert doc["errors"] == [error]


def test_a_setup_refusal_prints_refused_to_start(monkeypatch, capsys) -> None:
    """🔴 Before: a refused setup printed nothing on stdout, so a script reading the json read
    nothing at all."""
    _gateway(monkeypatch, _document(), refuse="/api/chat/sessions")
    assert cli_run._run_one(_args()) == 1
    doc, err = _printed(capsys)
    assert set(doc) == FIELDS
    assert (doc["ending"], doc["outcome"]) == ("refused_to_start", None)
    assert doc["errors"] == [
        {
            "code": "chat_name_refused",
            "message": "That name is another kind of session's, so no chat was made.",
            "retryable": False,
        }
    ]
    assert "personalclaw run:" in err


def test_no_gateway_exits_3(monkeypatch, capsys) -> None:
    """🔴 Before: exit 1, the status of a turn that failed."""

    def reach(port=None):
        raise home_gateway.GatewayError("nothing answers on port 1")

    monkeypatch.setattr(home_gateway, "reach", reach)
    assert cli_run._run_one(_args()) == run_result.EXIT_NO_GATEWAY == 3
    doc, _ = _printed(capsys)
    assert doc["ending"] == "refused_to_start"
    assert [e["code"] for e in doc["errors"]] == ["gateway_unreachable"]


def test_a_gateway_that_cannot_be_started_exits_3(monkeypatch, capsys) -> None:
    def reach(port=None):
        raise home_gateway.NoGatewayRunning("no gateway of this home is running")

    monkeypatch.setattr(home_gateway, "reach", reach)
    monkeypatch.setattr(
        cli_run,
        "start_transient_gateway",
        lambda: (_ for _ in ()).throw(cli_run.RunError("the gateway did not start")),
    )
    assert cli_run._run_one(_args()) == 3
    doc, _ = _printed(capsys)
    assert [e["code"] for e in doc["errors"]] == ["gateway_unreachable"]


def _stopped_by_the_run(why: str, signum: int = 0) -> cli_run._Ending:
    ending = cli_run._Ending()
    ending.stop(why)
    ending.signum = signum
    ending.answer = {"stopped": True}
    ending.ended = True
    return ending


def test_a_timeout_ends_time_limit(monkeypatch, capsys) -> None:
    _gateway(monkeypatch, _document("stopped", text="Half an ans"))
    _turn(monkeypatch, ending=_stopped_by_the_run(cli_run.TIMED_OUT))
    assert cli_run._run_one(_args()) == 1
    doc, err = _printed(capsys)
    assert (doc["ending"], doc["outcome"]) == ("time_limit", "stopped")
    assert [e["code"] for e in doc["errors"]] == ["turn_timeout"]
    assert doc["errors"][0]["retryable"] is True
    assert "did not finish within 5s" in err, err


def test_a_signal_keeps_its_exit_status(monkeypatch, capsys) -> None:
    _gateway(monkeypatch, _document("stopped", text="Half"))
    _turn(monkeypatch, ending=_stopped_by_the_run(cli_run.CANCELLED, signal.SIGINT))
    assert cli_run._run_one(_args()) == 128 + signal.SIGINT
    doc, _ = _printed(capsys)
    assert doc["ending"] == "stopped"


def test_a_turn_whose_document_cannot_be_read_is_said_from_its_frames(monkeypatch, capsys) -> None:
    """The gateway answered the turn but not its document: the result says what the frames
    did, rather than nothing."""
    _gateway(monkeypatch, None)
    _turn(monkeypatch, "complete", "PO", "NG")
    assert cli_run._run_one(_args()) == 0
    doc, _ = _printed(capsys)
    assert (doc["text"], doc["ending"], doc["outcome"]) == ("PONG", "answered", "complete")


def test_the_result_is_one_typed_record() -> None:
    """``RunResult.to_dict`` holds every field, its version first, the way it prints."""
    result = run_result.RunResult(
        session="s", message_id="msg_x", outcome=None, ending=run_result.REFUSED_TO_START
    )
    out = result.to_dict()
    assert list(out)[0] == "format_version" and set(out) == FIELDS
    assert set(out) == {f.name for f in dataclasses.fields(run_result.RunResult)}
