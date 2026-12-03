"""``personalclaw run --format streaming-json`` starts and ends with a record (#4010).

Its first line is ``run_started`` (who answers the run, under what posture), then the turn's
frames, and its last line is ``run_result``: the same result ``--format json`` prints. 🔴 Before,
the stream was the frames alone, so a reader could not tell a run that ended from one cut short.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from personalclaw import cli_run, home_gateway, run_result, turns

pytestmark = pytest.mark.quick


_AT = "2026-11-25T10:00:00+00:00"

#: What ``run_started`` says, every key always there.
STARTED = {
    "type",
    "format_version",
    "gateway",
    "session",
    "agent",
    "runtime",
    "model_ref",
    "task_mode",
    "memory_mode",
    "grants",
    "tools",
    "mcp",
    "apps",
}


def _args(*, allow: bool = False):
    import argparse

    return argparse.Namespace(
        prompt="hi",
        format="streaming-json",
        agent="",
        model="",
        session="",
        cwd="",
        allow=allow,
        timeout=5.0,
        port=1,
    )


def _gateway(monkeypatch, *, refuse: bool = False) -> None:
    def reach(port=None):
        return home_gateway.HomeGateway(home=Path("/home/user/.personalclaw"), port=1, pid=0)

    def api(port, token, path, body=None):
        if refuse and path == "/api/chat/task-mode":
            raise cli_run.RouteRefused(
                f"{path} failed: HTTP 400", status=400, reason="no such mode", code="invalid_mode"
            )
        if "/turns/" in path:
            said = turns.TextPart(id="p1", at=_AT, updated_at=_AT, text="hello")
            reply = turns.Message(
                id="msg_reply", session="s", role="assistant", ts=_AT, parts=(said,), shown=True
            )
            return {"state": "settled", "outcome": "complete", "reply": reply.to_dict()}
        return {"agent": "researcher", "model": "local/qwen"} if path.count("/") == 4 else {}

    monkeypatch.setattr(home_gateway, "reach", reach)
    monkeypatch.setattr(cli_run, "mint_local_token", lambda *a, **k: "tok")
    monkeypatch.setattr(cli_run, "_api", api)
    monkeypatch.setattr(
        cli_run, "_gateway_facts", lambda port, token: {"version": "0.4.1", "api_version": 1}
    )

    async def consume(port, token, collector, prompt, timeout):
        key = collector.session_key
        collector.feed({"type": "chat_chunk", "data": {"session": key, "content": "hello"}})
        collector.feed({"type": "chat_done", "data": {"session": key, "outcome": "complete"}})

    monkeypatch.setattr(cli_run, "_consume", consume)


def _lines(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]


def test_the_stream_starts_with_run_started_and_ends_with_run_result(monkeypatch, capsys) -> None:
    _gateway(monkeypatch)
    assert cli_run._run_one(_args()) == 0
    lines = _lines(capsys)
    first, *frames, last = lines
    assert first["type"] == "run_started" and set(first) == STARTED, sorted(set(first) ^ STARTED)
    assert (first["agent"], first["model_ref"], first["task_mode"]) == (
        "researcher",
        "local/qwen",
        "ask",
    )
    assert first["gateway"] == {"version": "0.4.1", "api_version": 1}
    assert first["grants"] == [] and first["format_version"] == run_result.FORMAT_VERSION
    assert [f["type"] for f in frames] == ["chat_chunk", "chat_done"]
    assert last["type"] == "run_result"
    assert (last["ending"], last["text"], last["message_id"]) == (
        "answered",
        "hello",
        last["message_id"],
    )
    assert {k for k in last if k != "type"} == {
        f for f in run_result.RunResult.__dataclass_fields__
    }


def test_a_run_with_the_write_grant_says_it_in_run_started(monkeypatch, capsys) -> None:
    _gateway(monkeypatch)
    monkeypatch.setattr(cli_run, "grant_writes", lambda *a, **k: None)
    cli_run._run_one(_args(allow=True))
    first = _lines(capsys)[0]
    assert (first["task_mode"], first["grants"]) == ("agent", ["trust"])


def test_a_refused_setup_still_starts_and_ends_with_a_record(monkeypatch, capsys) -> None:
    """The gateway refused the run's posture before any turn: the stream still opens with
    ``run_started``, with what is known, and closes with the ``refused_to_start`` result."""
    _gateway(monkeypatch, refuse=True)
    assert cli_run._run_one(_args()) == 1
    lines = _lines(capsys)
    assert [line["type"] for line in lines] == ["run_started", "run_result"]
    assert lines[0]["gateway"] is None
    assert lines[1]["ending"] == "refused_to_start"
    assert [e["code"] for e in lines[1]["errors"]] == ["invalid_mode"]
