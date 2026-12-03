"""Voice input never hangs: the microphone's transcription is held to a deadline its clip sets.

🔴 Before: ``POST /api/stt/transcribe`` awaited the speech model with no deadline, so a model that
never answered left the composer waiting for good, with nothing to say why. And a model that runs
inside the gateway was asked on the gateway's own event loop, so one that blocked its coroutine
stopped every other request the gateway was serving.

Driven through the route with fake models: one that never answers, one that is slow, one that
fails once, and in-process ones that block their coroutine or hang their thread.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from unittest.mock import patch

import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from personalclaw import transcribe
from personalclaw.local_models.provider import LocalModelProvider
from personalclaw.sdk.stt import SttError
from personalclaw.stt.handlers import register_stt_routes
from personalclaw.stt.provider import SttProvider
from personalclaw.voice.duplex import VOICE_DISCLAIMER

pytestmark = pytest.mark.deep


#: How long a test clip may take: short, so a test that waits it out stays quick.
DEADLINE = 0.4
#: How long a health check may take while a model works (the event-loop rails' bound).
HEALTH_BOUND = 0.7


class _Remote(SttProvider):
    """A remote model: its transcription is an await, as an HTTP call is."""

    def __init__(self, *, delay: float | None = None, fail_first: bool = False) -> None:
        self.delay = delay  # None: never answers
        self.fail_first = fail_first
        self.calls = 0

    @property
    def name(self) -> str:
        return "remote-stt"

    @property
    def display_name(self) -> str:
        return "Remote STT"

    async def is_available(self) -> bool:
        return True

    async def transcribe(self, audio_path: str, model: str = "", language: str = "") -> str | None:
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise SttError("The service said no this once.")
        if self.delay is None:
            await asyncio.Event().wait()
        await asyncio.sleep(self.delay or 0)
        return "hello there"


class _InProcess(SttProvider, LocalModelProvider):
    """A model that runs inside the gateway: it blocks its own coroutine for *block* seconds, or
    until *release* is set."""

    def __init__(self, *, block: float = 0.0, release: threading.Event | None = None) -> None:
        self.block = block
        self.release = release
        self.calls = 0

    @property
    def name(self) -> str:
        return "local-stt"

    @property
    def display_name(self) -> str:
        return "Local STT"

    async def is_available(self) -> bool:
        return True

    async def list_models(self):
        return []

    async def download_model(self, model_name: str) -> bool:
        return False

    async def delete_model(self, model_name: str) -> bool:
        return False

    async def transcribe(self, audio_path: str, model: str = "", language: str = "") -> str | None:
        self.calls += 1
        if self.release is not None:
            self.release.wait(10)  # blocks this thread, as a stuck native decode does
        else:
            time.sleep(self.block)  # blocks the coroutine's loop
        return "said in process"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Every reader the microphone's endpoint touches reads this scratch home; clips spool to
    ``spool/`` so a test can see which are left."""
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
    spool = tmp_path / "spool"
    spool.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(spool))
    # raising=False: the red-first leg runs these rows on the tree before the deadline existed.
    monkeypatch.setattr(transcribe, "DEADLINE_FLOOR_S", DEADLINE, raising=False)
    monkeypatch.setattr(transcribe, "DEADLINE_PER_AUDIO_S", 0.0, raising=False)
    if _runs() is not None:
        monkeypatch.setattr(_runs(), "_last_timeout", None)
    # A clip's length is not read (ffmpeg on a busy machine took longer than these deadlines).
    monkeypatch.setattr(transcribe, "audio_seconds", lambda _path: None)
    return tmp_path


def _app(home):
    from personalclaw.dashboard.handlers.core import api_stt_transcribe

    app = web.Application()
    app["state"] = _make_state(home)
    app.router.add_post("/api/stt/transcribe", api_stt_transcribe)
    register_stt_routes(app)  # and what the gateway does when it stops

    async def _ping(_request):
        return web.json_response({"ok": True})

    app.router.add_get("/ping", _ping)
    return app


def _runs():
    """``personalclaw.stt.runs``, or ``None`` on a tree without it (the red-first leg)."""
    try:
        from personalclaw.stt import runs
    except ImportError:
        return None
    return runs


def _bind(provider: SttProvider):
    return patch("personalclaw.stt.registry.active_stt", return_value=(provider, "stt-v1"))


@contextlib.asynccontextmanager
async def _served(home, model: SttProvider):
    """A client of the route with *model* bound; on the way out, every run it started has ended
    (a run outlives its request), so none writes to a home the test has closed."""
    with _bind(model):
        async with TestClient(TestServer(_app(home))) as client:
            try:
                yield client
            finally:
                held = _runs()._runs if _runs() is not None else {}
                runs = held.get(asyncio.get_running_loop(), {}).values()
                left = [r.task for r in runs if getattr(r, "task", None) is not None]
                if left:
                    await asyncio.wait(left, timeout=5)


def _heard(text: str) -> tuple[int, dict]:
    """The route's answer for a clip that became *text* (this home reads the voice disclaimer's
    default, on)."""
    return 200, {"text": text, "input_origin": "voice", "disclaimer": VOICE_DISCLAIMER}


def _clip(data: bytes = b"\x00\x01\x02") -> FormData:
    form = FormData()
    form.add_field("audio", data, filename="recording.webm", content_type="audio/webm")
    return form


async def _post(client, data: bytes = b"\x00\x01\x02", query: str = ""):
    resp = await client.post(f"/api/stt/transcribe{query}", data=_clip(data))
    return resp.status, await resp.json()


def _timed_out(sentence_span: str = "1 second") -> dict:
    return {
        "error": {
            "code": "stt_timeout",
            "message": f"Speech-to-text didn't finish within {sentence_span}, so it stopped "
            "waiting. Try again, or pick another speech model in Settings → Models & Providers → "
            "Models.",
        }
    }


# ── the deadline ──


def test_the_deadline_scales_with_the_clip_and_has_a_floor_and_a_cap():
    assert transcribe.transcription_deadline(None) == 45.0
    assert transcribe.transcription_deadline(10.0) == 75.0
    # No length known: estimated from the bytes at 32 kbps (40 kB is 10 s).
    assert transcribe.transcription_deadline(None, 40_000) == 75.0
    assert transcribe.transcription_deadline(3600.0) == 600.0


@pytest.mark.asyncio
async def test_the_clip_length_the_composer_sends_sets_the_deadline(home, monkeypatch):
    asked: list[tuple] = []

    def _deadline(seconds, size=0):
        asked.append((seconds, size))
        return DEADLINE

    monkeypatch.setattr(transcribe, "transcription_deadline", _deadline)
    async with _served(home, _Remote(delay=0)) as client:
        assert (await _post(client, query="?seconds=12.5"))[0] == 200
        assert (await _post(client, b"other", query="?seconds=nonsense"))[0] == 200

    assert asked == [(12.5, 3), (None, 5)]


# ── a model that never answers, or is slow ──


@pytest.mark.asyncio
async def test_a_model_that_never_answers_is_given_up_on_at_the_deadline_with_a_sentence(home):
    """🔴 Red before: the request never answered."""
    async with _served(home, _Remote(delay=None)) as client:
        started = time.monotonic()
        status, body = await asyncio.wait_for(_post(client), timeout=5)
        waited = time.monotonic() - started

    assert (status, body) == (504, _timed_out())
    assert waited < 3
    assert _runs().last_timeout()["model"] == "remote-stt:stt-v1", "the Doctor's record"


@pytest.mark.asyncio
async def test_a_retry_of_a_slow_clip_picks_up_the_run_already_going(home):
    model = _Remote(delay=DEADLINE * 1.6)
    async with _served(home, model) as client:
        first = await _post(client)
        second = await _post(client)

    assert first == (504, _timed_out())
    assert second == _heard("hello there")
    assert model.calls == 1, "the retry waited on the first run rather than starting over"
    assert _runs().last_timeout() is None, "a run of that model succeeded: the record is cleared"


@pytest.mark.asyncio
async def test_a_transcript_that_finished_after_its_request_gave_up_is_there_for_the_retry(home):
    model = _Remote(delay=DEADLINE * 1.3)
    async with _served(home, model) as client:
        assert (await _post(client))[0] == 504
        await asyncio.sleep(DEADLINE)  # it finishes meanwhile
        started = time.monotonic()
        again = await _post(client)
        took = time.monotonic() - started

    assert again == _heard("hello there")
    assert took < DEADLINE / 2
    assert model.calls == 1


@pytest.mark.asyncio
async def test_a_failed_run_is_run_again_on_retry(home):
    model = _Remote(delay=0, fail_first=True)
    async with _served(home, model) as client:
        first = await _post(client)
        second = await _post(client)

    assert first == (502, {"error": "The service said no this once."})
    assert second[0] == 200
    assert model.calls == 2


@pytest.mark.asyncio
async def test_each_clip_file_goes_when_its_run_ends_and_a_retrys_copy_at_once(home):
    model = _Remote(delay=DEADLINE * 1.6)
    spool = home / "spool"
    async with _served(home, model) as client:
        assert (await _post(client))[0] == 504
        assert len(list(spool.iterdir())) == 1, "the run still has its clip"
        retry = asyncio.ensure_future(_post(client))
        await asyncio.sleep(0.1)
        assert len(list(spool.iterdir())) == 1, "the retry's copy went at once"
        assert (await retry)[0] == 200

    assert list(spool.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", ["_bound_model", "transcription_deadline", "_start_or_join"])
async def test_a_clip_whose_run_never_starts_leaves_no_file(home, fails):
    # The run owns the clip's file once it has started. Anything that fails before then (reading
    # the bound model, the deadline, starting the run) still takes the file with it: a recording
    # never stays in the spool because its run never began.
    where = (
        "personalclaw.transcribe" if fails == "transcription_deadline" else "personalclaw.stt.runs"
    )
    spool = home / "spool"
    async with _served(home, _Remote()) as client:
        with patch(f"{where}.{fails}", side_effect=RuntimeError("the run never starts")):
            status, _ = await _post(client)
    assert status >= 500, "a run that never started still answered as heard"
    assert list(spool.iterdir()) == [], "the clip stayed in the spool"


@pytest.mark.asyncio
async def test_a_request_cancelled_before_its_run_starts_leaves_no_file(home):
    # A cancel while the route still waits (the gateway stopping) comes as CancelledError, which
    # the Lexicon read does not catch. The route reads the Lexicon's terms before it spools the
    # clip, so nothing is awaited between the spool and the run taking the file.
    async def cancelled():
        raise asyncio.CancelledError

    spool = home / "spool"
    async with _served(home, _Remote()) as client:
        with patch("personalclaw.dashboard.handlers.core._stt_bias_terms", side_effect=cancelled):
            with contextlib.suppress(Exception):
                await _post(client)
    assert list(spool.iterdir()) == [], "the clip stayed in the spool"


@pytest.mark.asyncio
async def test_a_model_that_never_says_whether_it_is_ready_gets_a_sentence(home, monkeypatch):
    from personalclaw.dashboard.handlers import core

    class _Silent(_Remote):
        async def is_available(self) -> bool:
            await asyncio.Event().wait()
            return True

    monkeypatch.setattr(core, "_STT_READY_WITHIN_S", DEADLINE)
    async with _served(home, _Silent()) as client:
        status, body = await asyncio.wait_for(_post(client), timeout=5)

    assert status == 504
    assert body["error"]["code"] == "stt_timeout"
    assert body["error"]["message"].startswith("The speech model didn't say whether it's ready")


# ── a model that runs inside the gateway ──


async def _health_while(client, request) -> tuple[float, tuple]:
    """How long a health check took while *request* ran, and what *request* answered."""
    running = asyncio.ensure_future(request)
    # Timed from when the check was due, not from when this coroutine got to send it: a loop the
    # model blocks holds this sleep too, and timing from after it would read the check as quick.
    due = time.monotonic() + 0.15
    await asyncio.sleep(0.15)
    resp = await client.get("/ping")
    assert resp.status == 200
    took = time.monotonic() - due
    return took, await running


@pytest.mark.asyncio
async def test_an_in_process_model_that_blocks_leaves_the_gateway_answering(home, monkeypatch):
    """🔴 Red before: the model was asked on the gateway's loop, and the health check waited the
    whole 1.2 s it blocked."""
    monkeypatch.setattr(transcribe, "DEADLINE_FLOOR_S", 5.0)
    async with _served(home, _InProcess(block=1.2)) as client:
        took, answer = await _health_while(client, _post(client))

    assert took < HEALTH_BOUND, f"the health check waited {took:.2f}s on the model"
    assert answer == _heard("said in process")


BUSY = (
    "Speech-to-text is still busy with 2 recordings that haven't finished. Restart PersonalClaw, "
    "or pick another speech model in Settings → Models & Providers → Models."
)


@pytest.mark.asyncio
async def test_an_in_process_model_stuck_in_every_slot_answers_a_new_clip_at_once(home):
    """A stuck decode can't be stopped (a thread can't be cancelled). Each clip still answers at
    its deadline and the gateway keeps answering; once every slot holds a clip past its deadline,
    a new clip is answered at once with ``stt_busy``, never left to wait, and no thread is added."""
    release = threading.Event()
    model = _InProcess(release=release)
    async with _served(home, model) as client:
        try:
            took, first = await _health_while(client, _post(client, b"one"))
            second = await _post(client, b"two")
            started = time.monotonic()
            third = await _post(client, b"three")
            fast = time.monotonic() - started
            running, stuck = transcribe.in_process_running(), _runs().stuck()
        finally:
            release.set()
        for _ in range(100):
            if transcribe.in_process_running() == 0:
                break
            await asyncio.sleep(0.05)
        left, unstuck = transcribe.in_process_running(), _runs().stuck()

    assert took < HEALTH_BOUND
    assert first == (504, _timed_out())
    still = " An earlier recording is still running on it."
    assert second == (
        504,
        {"error": {**_timed_out()["error"], "message": _timed_out()["error"]["message"] + still}},
    )
    assert third == (503, {"error": {"code": "stt_busy", "message": BUSY}})
    assert fast < DEADLINE / 2, "answered at once"
    assert (running, stuck) == (transcribe.IN_PROCESS_AT_ONCE, transcribe.IN_PROCESS_AT_ONCE)
    assert model.calls == transcribe.IN_PROCESS_AT_ONCE, "the third clip never got a thread"
    assert (left, unstuck) == (0, 0), "released, every thread ended and nothing is stuck"


@pytest.mark.asyncio
async def test_a_kept_transcript_is_its_words_only_in_memory_and_never_logged(home, caplog):
    """The late result kept for a retry holds the transcript's text alone: no clip file is left,
    nothing of it is logged, and it goes when the gateway stops."""
    from personalclaw.stt.provider import TranscriptResult, TranscriptSegment, TranscriptWord

    class _Rich(_Remote):
        async def transcribe_detailed(self, audio_path, *, model="", language="", bias_terms=None):
            await asyncio.sleep(DEADLINE * 1.3)
            word = TranscriptWord(0.0, 0.5, "secret-plan", 0.9)
            return TranscriptResult(
                text="secret-plan words",
                duration=1.0,
                segments=[TranscriptSegment(0.0, 1.0, "secret-plan words", words=[word])],
            )

    caplog.set_level("DEBUG")
    async with _served(home, _Rich()) as client:
        loop = asyncio.get_running_loop()
        assert (await _post(client))[0] == 504
        await asyncio.sleep(DEADLINE)
        kept = [r.kept for r in _runs()._runs[loop].values()]
        files = list((home / "spool").iterdir())

    assert [(k.text, k.segments) for k in kept] == [("secret-plan words", [])]
    assert files == []
    assert "secret-plan" not in caplog.text
    assert _runs()._runs.get(loop) is None, "dropped when the gateway stopped"


@pytest.mark.asyncio
async def test_an_in_process_model_is_asked_whether_it_is_ready_off_the_loop(home):
    class _SlowToSay(_InProcess):
        async def is_available(self) -> bool:
            time.sleep(1.2)
            return True

    async with _served(home, _SlowToSay()) as client:
        took, answer = await _health_while(client, _post(client))

    assert took < HEALTH_BOUND
    assert answer[0] == 200


@pytest.mark.asyncio
async def test_a_caller_that_stops_waiting_leaves_the_slot_held_until_its_thread_ends():
    """A caller's own deadline (a knowledge step's budget) cancels its wait, not the decode: the
    slot stays held until the thread ends, so callers that give up never add threads."""
    release = threading.Event()
    model = _InProcess(release=release)
    try:
        for clip in ("a.wav", "b.wav", "c.wav"):
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(transcribe.call_provider(model, "transcribe", clip), 0.2)
        running, calls = transcribe.in_process_running(), model.calls
    finally:
        release.set()
    assert (running, calls) == (transcribe.IN_PROCESS_AT_ONCE, transcribe.IN_PROCESS_AT_ONCE)
    for _ in range(100):
        if transcribe.in_process_running() == 0:
            break
        await asyncio.sleep(0.05)
    assert transcribe.in_process_running() == 0


@pytest.mark.asyncio
async def test_an_in_process_call_carries_the_callers_scope():
    """The call runs in the context of the code that made it, as the gateway's worker pool does:
    a store or model it reaches knows which session the work derives from."""
    import contextvars

    mark: contextvars.ContextVar[str] = contextvars.ContextVar("mark", default="")
    seen: list[str] = []

    class _Reads(_InProcess):
        async def transcribe(self, audio_path: str, model: str = "", language: str = "") -> str:
            seen.append(mark.get())
            seen.append(await asyncio.get_running_loop().run_in_executor(None, mark.get))
            return ""

    mark.set("chat:abc")
    await transcribe.call_provider(_Reads(), "transcribe", "clip.wav")
    assert seen == ["chat:abc", "chat:abc"]


def test_the_composer_mirrors_the_deadline():
    """The composer stops waiting on its own a margin after the gateway would
    (``transcribeDeadlineMs``), from the same numbers."""
    from pathlib import Path

    api = (Path(__file__).resolve().parents[1] / "web/src/lib/api.ts").read_text(encoding="utf-8")
    assert (
        f"STT_DEADLINE = {{ floorS: {transcribe.DEADLINE_FLOOR_S:g}, perAudioS: "
        f"{transcribe.DEADLINE_PER_AUDIO_S:g}, capS: {transcribe.DEADLINE_CAP_S:g}, "
        f"bytesPerS: {transcribe._ESTIMATE_BYTES_PER_S:g} }}"
    ) in api
