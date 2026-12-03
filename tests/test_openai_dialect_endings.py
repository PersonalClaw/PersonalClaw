"""The chat-completions door says ``stop`` only for an answer (#4010).

The door reads how its turn ended from the turn's document, as every headless door does
(``run_result``), and maps it: ``answered`` ends ``finish_reason: "stop"``; a reply cut off part
way keeps the text that arrived and ends ``"length"``; a turn waiting on an approval is ``409
needs_approval``; any other ending is ``502`` with its code (``turn_stopped``,
``turn_interrupted``, ``turn_failed``), and a streamed one ends with that error instead of a final
frame. 🔴 Before, a stopped or failed turn answered ``"stop"`` with its error inline, and so did
one waiting on an approval, as if each were an answer.

The turn runner and its document are stand-ins: the runner queues scripted rows, and the reader
answers the document each test names.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import door_fakes
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from personalclaw import turns
from personalclaw.inbound import auth
from personalclaw.inbound import openai_dialect as dialect

pytestmark = pytest.mark.deep


_AT = "2026-11-25T10:00:00+00:00"


class _Session:
    """The parts of a chat the door touches."""

    take_in_at_door = door_fakes.take_in_at_door

    def __init__(self, key: str, agent: str = "") -> None:
        self.key = key
        self.agent = agent
        self.messages: list[dict] = []
        self._pending: list[dict] = []
        self._owed_subagent_endings: list[str] = []
        self._has_reader = False
        self.task = None
        self.event = asyncio.Event()

    def append(self, role: str, content: str, cls: str = "", ts: str = "", **kw: Any) -> None:
        row = {"role": role, "content": content, "cls": cls, "ts": ts}
        self.messages.append(row)
        self._pending.append(row)
        self.event.set()

    def drain(self) -> list[dict]:
        out = list(self._pending)
        self._pending.clear()
        return out

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


class _Sessions:
    def forget_conversation(self, key: str) -> None:
        pass


class _State:
    def __init__(self) -> None:
        self._sessions: dict[str, _Session] = {}
        self._background_tasks: set = set()
        self.sessions = _Sessions()

    def get_or_create_session(self, name=None, agent="", **kw: Any) -> _Session:
        if name not in self._sessions:
            self._sessions[name] = _Session(name, agent=agent)
        return self._sessions[name]


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    """A private home, and no surface token or spent rate kept from one test to the next: a token
    minted here is mirrored into ``os.environ`` (``create_surface_token``), so it is cleared on
    both sides, as ``tests/test_openai_dialect.py`` does."""
    import os

    from personalclaw.inbound import caps

    name = f"PERSONALCLAW_INBOUND_{dialect.OPENAI_SURFACE.upper()}_TOKEN"
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    monkeypatch.delenv(name, raising=False)
    caps.reset_for_tests()
    yield
    caps.reset_for_tests()
    os.environ.pop(name, None)


def _enable(monkeypatch) -> None:
    from personalclaw.config.external_access import ExternalAccessConfig
    from personalclaw.config.external_access import ExternalAccessSurfaceConfig as Surface
    from personalclaw.config.loader import AgentConfig, AppConfig

    cfg = AppConfig()
    cfg.external_access = ExternalAccessConfig(
        enabled=True, openai=Surface(enabled=True, allow_remote=False)
    )
    cfg.agents = {"researcher": AgentConfig()}
    cfg.default_agent = "researcher"
    monkeypatch.setattr(AppConfig, "load", staticmethod(lambda *a, **k: cfg))


def _reply(*parts: turns.Part, finish: str = "") -> dict[str, Any]:
    return turns.Message(
        id="msg_reply",
        session="s",
        role="assistant",
        ts=_AT,
        parts=parts,
        parent_id="msg_start",
        attempt=1,
        shown=True,
        settled_at=_AT,
        facts=turns.MessageFacts(finish_reason=finish),  # type: ignore[arg-type]
    ).to_dict()


def _document(outcome: str, reply: dict[str, Any] | None = None, error: Any = None) -> Any:
    def read(session: Any, message_id: str) -> dict[str, Any]:
        return {
            "session": session.key,
            "message_id": message_id,
            "state": "settled",
            "outcome": outcome,
            "reply": reply,
            "error": error,
        }

    return read


_ANSWER = [("chunk", "hello", "chunk"), ("done", "", "done")]


async def _client(
    monkeypatch,
    read: Any,
    rows: list[tuple[str, str, str]] = _ANSWER,
    runs: list[str] | None = None,
):
    _enable(monkeypatch)

    async def run(state, session, message):  # noqa: ANN001
        if runs is not None:
            runs.append(session.key)
        for role, content, cls in rows:
            session.append(role, content, cls)
            await asyncio.sleep(0)

    async def no_move(*_a: Any, **_k: Any) -> None:
        raise AssertionError("no request here names another agent")

    app = web.Application()
    app["state"] = _State()
    dialect.register_routes(app, turn_runner=run, agent_mover=no_move, turn_reader=read)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {auth.create_surface_token(dialect.OPENAI_SURFACE)}"}


def _body(**extra: Any) -> str:
    return json.dumps(
        {"model": "researcher", "messages": [{"role": "user", "content": "hi"}], **extra}
    )


async def _ask(monkeypatch, read: Any, rows=_ANSWER, *, stream: bool = False):
    client = await _client(monkeypatch, read, rows)
    try:
        resp = await client.post(dialect.ROUTE_CHAT, data=_body(stream=stream), headers=_auth())
        return resp.status, (await resp.text())
    finally:
        await client.close()


def _frames(raw: str) -> list[dict]:
    return [
        json.loads(line[len("data: ") :])
        for line in raw.splitlines()
        if line.startswith("data: ") and line.strip() != "data: [DONE]"
    ]


@pytest.mark.asyncio
async def test_an_answer_finishes_stop(monkeypatch) -> None:
    status, raw = await _ask(monkeypatch, _document("complete"))
    body = json.loads(raw)
    assert status == 200
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["choices"][0]["message"]["content"] == "hello"


@pytest.mark.asyncio
async def test_an_approval_wait_answers_409_needs_approval(monkeypatch) -> None:
    rows = [("chunk", "I need to write a file.", "chunk"), ("permission", "write_file", "")]
    status, raw = await _ask(monkeypatch, _document("complete"), rows)
    assert status == 409
    assert json.loads(raw)["error"]["code"] == "needs_approval"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "code"),
    [("error", "turn_failed"), ("stopped", "turn_stopped"), ("interrupted", "turn_interrupted")],
)
async def test_an_error_answers_502_with_its_code(monkeypatch, outcome, code) -> None:
    """🔴 Before: ``finish_reason: "stop"``, with the error inline as if it were the answer."""
    error = {"code": "turn_failed", "message": "the provider refused the request"}
    rows = [("error", "the provider refused the request", ""), ("done", "", "done")]
    status, raw = await _ask(
        monkeypatch, _document(outcome, error=error if outcome == "error" else None), rows
    )
    body = json.loads(raw)
    assert status == 502, body
    assert body["error"]["code"] == code
    assert "choices" not in body
    if outcome == "error":
        assert body["error"]["message"] == "the provider refused the request"


@pytest.mark.asyncio
async def test_a_reply_cut_off_part_way_keeps_its_text_and_ends_length(monkeypatch) -> None:
    """Settled on the issue: an answer cut off part way keeps the text that arrived."""
    text = turns.TextPart(id="p1", at=_AT, updated_at=_AT, text="hello")
    status, raw = await _ask(monkeypatch, _document("complete", _reply(text, finish="length")))
    body = json.loads(raw)
    assert status == 200
    assert body["choices"][0]["finish_reason"] == "length"
    assert body["choices"][0]["message"]["content"] == "hello"


@pytest.mark.asyncio
async def test_a_reply_cut_short_by_a_stop_keeps_its_text_and_ends_length(monkeypatch) -> None:
    cut = turns.NoticePart(id="p2", at=_AT, updated_at=_AT, notice="cut_short", text="Cut short.")
    status, raw = await _ask(monkeypatch, _document("stopped", _reply(cut)))
    assert status == 200
    assert json.loads(raw)["choices"][0]["finish_reason"] == "length"


@pytest.mark.asyncio
async def test_a_streamed_answer_finishes_stop(monkeypatch) -> None:
    status, raw = await _ask(monkeypatch, _document("complete"), stream=True)
    frames = _frames(raw)
    assert status == 200
    assert frames[-1]["choices"][0]["finish_reason"] == "stop"
    assert "usage" in frames[-1]


@pytest.mark.asyncio
async def test_a_streamed_error_ends_with_its_error_not_stop(monkeypatch) -> None:
    rows = [("chunk", "Half", "chunk"), ("done", "", "done")]
    status, raw = await _ask(monkeypatch, _document("stopped"), rows, stream=True)
    frames = _frames(raw)
    assert status == 200, "a stream's status was sent with its first frame"
    assert frames[-1] == {
        "error": {
            "message": "The turn was stopped before it finished.",
            "type": "server_error",
            "code": "turn_stopped",
        }
    }
    assert all(f.get("choices", [{}])[0].get("finish_reason") != "stop" for f in frames)
    assert raw.rstrip().endswith("data: [DONE]")


@pytest.mark.asyncio
async def test_a_streamed_approval_wait_ends_with_needs_approval(monkeypatch) -> None:
    rows = [("chunk", "I need to write a file.", "chunk"), ("permission", "write_file", "")]
    _status, raw = await _ask(monkeypatch, _document("complete"), rows, stream=True)
    assert _frames(raw)[-1]["error"]["code"] == "needs_approval"


# ── what an OpenAI client reads ──────────────────────────────────────────────────────────────


def _shape(body: dict[str, Any]) -> tuple[str, ...]:
    """The keys of an error body's ``error``, sorted: OpenAI's shape is message, type, param and
    code."""
    return tuple(sorted(body["error"]))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "rows", "status"),
    [
        ("complete", [("permission", "write_file", "")], 409),
        ("stopped", _ANSWER, 502),
        ("interrupted", _ANSWER, 502),
        ("error", _ANSWER, 502),
    ],
)
async def test_a_turn_without_an_answer_answers_in_openais_error_shape(
    monkeypatch, outcome, rows, status
) -> None:
    got, raw = await _ask(monkeypatch, _document(outcome), rows)
    body = json.loads(raw)
    assert got == status
    assert _shape(body) == ("code", "message", "param", "type"), body
    assert all(isinstance(body["error"][k], str) and body["error"][k] for k in ("code", "message"))
    assert body["error"]["type"] in ("invalid_request_error", "server_error")


async def _sdk_create(
    monkeypatch,
    read: Any,
    rows,
    *,
    stream: bool,
    runs: list[str] | None = None,
    retries: int = 0,
) -> None:
    """Ask the door through the OpenAI SDK, as a caller's client would, reading a stream to its
    end; with *retries* the client may send it again (an OpenAI client's own default is 2)."""
    import httpx

    openai = pytest.importorskip("openai")
    client = await _client(monkeypatch, read, rows, runs)
    token = _auth()["Authorization"].removeprefix("Bearer ")
    sdk = openai.AsyncOpenAI(
        base_url=str(client.make_url("/v1")),
        api_key=token,
        max_retries=retries,
        http_client=httpx.AsyncClient(trust_env=False),
    )
    messages = [{"role": "user", "content": "hi"}]
    try:
        if stream:
            async for _chunk in await sdk.chat.completions.create(
                model="researcher", messages=messages, stream=True
            ):
                pass
        else:
            await sdk.chat.completions.create(model="researcher", messages=messages)
    finally:
        await sdk.close()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "rows", "status", "code"),
    [
        ("complete", [("permission", "write_file", "")], 409, "needs_approval"),
        ("stopped", _ANSWER, 502, "turn_stopped"),
        ("error", _ANSWER, 502, "turn_failed"),
    ],
)
async def test_an_openai_client_raises_the_turns_error_with_its_code(
    monkeypatch, outcome, rows, status, code
) -> None:
    """🔴 Before, the client read ``finish_reason: "stop"`` and an answer; now it raises, with the
    status, the code a script branches on and words a person can read."""
    openai = pytest.importorskip("openai")
    with pytest.raises(openai.APIStatusError) as raised:
        await _sdk_create(monkeypatch, _document(outcome), rows, stream=False)
    assert (raised.value.status_code, raised.value.code) == (status, code)
    assert "Error code" in str(raised.value) and raised.value.message


@pytest.mark.asyncio
async def test_an_openai_client_streaming_a_stopped_turn_raises_its_error(monkeypatch) -> None:
    openai = pytest.importorskip("openai")
    rows = [("chunk", "Half", "chunk"), ("done", "", "done")]
    with pytest.raises(openai.APIError) as raised:
        await _sdk_create(monkeypatch, _document("stopped"), rows, stream=True)
    assert raised.value.code == "turn_stopped"
    assert raised.value.message == "The turn was stopped before it finished."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "rows"),
    [("complete", [("permission", "write_file", "")]), ("stopped", _ANSWER), ("error", _ANSWER)],
)
async def test_a_turn_without_an_answer_is_not_sent_again_by_the_client(
    monkeypatch, outcome, rows
) -> None:
    """An OpenAI client sends a 409 or a 5xx again on its own (twice, by default), and each try
    would run the prompt as another turn: the answer says not to, so the turn runs once."""
    openai = pytest.importorskip("openai")
    runs: list[str] = []
    with pytest.raises(openai.APIStatusError) as raised:
        await _sdk_create(monkeypatch, _document(outcome), rows, stream=False, runs=runs, retries=2)
    assert raised.value.response.headers[dialect.SHOULD_RETRY_HEADER] == "false"
    assert len(runs) == 1, runs
