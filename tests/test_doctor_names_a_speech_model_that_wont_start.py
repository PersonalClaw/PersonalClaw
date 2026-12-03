"""The Doctor names the speech model the microphone uses, and why it can't transcribe.

🔴 Before: no row said anything about speech-to-text, so a microphone whose model could not start
(Faster Whisper in the desktop app, which can't install its library) looked like a gateway that
hangs on audio. ``speech.model`` names the bound model and fails, in one sentence, when its
provider is gone, when it won't start (the provider's own words), when its weights aren't
downloaded, and when its last recording ran past its deadline. Off, or no model chosen, passes.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from personalclaw.local_models.provider import LocalModelProvider
from personalclaw.resilience import speech_probe
from personalclaw.resilience.doctor import DoctorContext, all_probes
from personalclaw.stt import runs
from personalclaw.stt.provider import SttProvider

pytestmark = pytest.mark.quick


WONT_START = (
    "In-process speech-to-text needs faster-whisper, which ships with this app, not with "
    "PersonalClaw itself. Reinstall Faster Whisper from the Store. The desktop app cannot install "
    "it: use the server or container build there."
)


class _Whisper(SttProvider, LocalModelProvider):
    """An in-process model whose availability a test sets. Anything but asking whether it can run
    is a call the Doctor must never make: it would import the model, start it or fetch it."""

    def __init__(self, *, available=True, hang=False) -> None:
        self.available = available
        self.hang = hang
        self.asked: list[str] = []

    @property
    def name(self) -> str:
        return "faster_whisper"

    @property
    def display_name(self) -> str:
        return "Faster Whisper"

    async def is_available(self) -> bool:
        self.asked.append("is_available")
        if self.hang:
            await asyncio.Event().wait()
        return self.available

    async def unavailable_reason(self) -> str:
        self.asked.append("unavailable_reason")
        return WONT_START

    async def list_models(self):
        raise AssertionError("the Doctor listed the models, which imports the library")

    async def download_model(self, model_name: str) -> bool:
        raise AssertionError("the Doctor fetched weights")

    async def delete_model(self, model_name: str) -> bool:
        raise AssertionError("the Doctor deleted a model")

    async def transcribe(self, audio_path: str, model: str = "", language: str = "") -> str | None:
        raise AssertionError("the Doctor ran the model")


@contextlib.contextmanager
def _reading(provider, *, enabled=True, ref="faster-whisper:turbo", measured=None):
    """The microphone's model as the row reads it, and its app's last measured availability."""
    model = ref.split(":", 1)[1] if ref else ""
    with (
        patch.object(speech_probe, "_bound", lambda: (enabled, ref, provider, model)),
        patch.object(speech_probe, "_measured", lambda app: measured),
    ):
        yield


async def _row():
    return await speech_probe.probe_speech_model(DoctorContext())


@pytest.fixture(autouse=True)
def no_timeout(monkeypatch):
    monkeypatch.setattr(runs, "_last_timeout", None)


def test_the_row_is_registered_as_a_capability_of_its_own():
    probe = next(p for p in all_probes() if p.id == "speech.model")
    assert (probe.capability, probe.title) == ("speech", "Speech model")


@pytest.mark.asyncio
async def test_a_model_that_wont_start_is_named_with_its_providers_reason():
    whisper = _Whisper(available=False)
    with _reading(whisper):
        row = await _row()
    assert row.ok is False
    assert row.detail == f"Faster Whisper turbo won't start: {WONT_START}"
    assert row.remedy.startswith("No automatic fix — pick another speech model in Settings")
    assert whisper.asked == ["is_available", "unavailable_reason"]


@pytest.mark.asyncio
async def test_its_apps_measured_answer_is_read_and_the_model_is_not_asked():
    """The availability check ran in its child process and measured "no": the row says its
    reason and asks the model nothing."""
    whisper = _Whisper(available=True)
    with _reading(whisper, measured=("unavailable", WONT_START)):
        row = await _row()
    assert (row.ok, row.detail) == (False, f"Faster Whisper turbo won't start: {WONT_START}")
    assert whisper.asked == []


@pytest.mark.asyncio
async def test_a_model_stuck_in_every_slot_says_what_the_microphone_says(monkeypatch):
    monkeypatch.setattr(runs, "stuck", lambda: 2)
    with _reading(_Whisper()):
        row = await _row()
    assert row.ok is False
    assert row.detail == (
        "Faster Whisper turbo: Speech-to-text is still busy with 2 recordings that haven't "
        "finished. Restart PersonalClaw, or pick another speech model in Settings → Models & "
        "Providers → Models."
    )


@pytest.mark.asyncio
async def test_a_bound_model_with_no_provider_says_its_app_is_missing():
    with _reading(None):
        row = await _row()
    assert row.ok is False
    assert row.detail == "faster-whisper:turbo has no provider: its app isn't installed, or is off."


@pytest.mark.asyncio
async def test_a_model_whose_last_recording_ran_out_of_time_says_so():
    runs._last_timeout = {"model": "faster_whisper:turbo", "deadline": 75.0, "at": time.time()}
    with _reading(_Whisper()):
        row = await _row()
    assert row.ok is False
    assert row.detail == "Faster Whisper turbo's last recording ran out of time after 75 seconds."


@pytest.mark.asyncio
async def test_a_model_that_never_answers_is_said_to_be_silent(monkeypatch):
    monkeypatch.setattr(speech_probe, "ASK_WITHIN_S", 0.2)
    with _reading(_Whisper(hang=True)):
        row = await asyncio.wait_for(_row(), timeout=5)
    assert row.ok is False
    assert row.detail == "Faster Whisper turbo didn't say whether it can run within 1 second."
    assert row.remedy == (
        "No automatic fix — restart PersonalClaw, or pick another speech model in Settings → "
        "Models & Providers → Models."
    )


@pytest.mark.asyncio
async def test_a_model_that_can_run_passes_and_off_or_none_chosen_passes_too():
    whisper = _Whisper()
    with _reading(whisper):
        assert (await _row()).detail == "Faster Whisper turbo can run."
    assert whisper.asked == ["is_available"], "it only asked whether it can run"
    with _reading(_Whisper(), enabled=False, ref=""):
        row = await _row()
        assert (row.ok, row.detail) == (True, "Speech-to-text is off.")
    with _reading(None, ref=""):
        row = await _row()
        assert (row.ok, row.detail) == (True, "No speech model is chosen.")


def test_the_microphones_model_is_read_from_its_binding(monkeypatch):
    whisper = _Whisper()
    monkeypatch.setattr(
        "personalclaw.providers.use_cases.active_model_refs", lambda uc: ["faster-whisper:turbo"]
    )
    monkeypatch.setattr(
        "personalclaw.providers.use_cases.load_use_case_settings", lambda uc: {"enabled": True}
    )
    monkeypatch.setattr(
        "personalclaw.stt.registry.provider_named",
        lambda name: whisper if name == "faster-whisper" else None,
    )
    assert speech_probe._bound() == (True, "faster-whisper:turbo", whisper, "turbo")


def test_the_measured_answer_is_a_peek_at_the_apps_speech_record(monkeypatch):
    from personalclaw.providers import availability, registry

    record = SimpleNamespace(
        name="faster-whisper",
        provider_config=SimpleNamespace(
            implementation="provider:create_provider", capabilities=["stt"]
        ),
    )
    peeked: list[tuple[str, str]] = []

    class _Board:
        def peek(self, name, implementation):
            peeked.append((name, implementation))
            return availability.Availability("unavailable", WONT_START)

        def read(self, *_a):
            raise AssertionError("a read schedules a measurement; the Doctor only peeks")

    monkeypatch.setattr(availability, "get_availability_board", lambda: _Board())
    monkeypatch.setattr(
        registry,
        "get_provider_registry",
        lambda: SimpleNamespace(
            list_for_app=lambda app: [record] if app == "faster-whisper" else []
        ),
    )
    assert speech_probe._measured("faster-whisper") == ("unavailable", WONT_START)
    assert peeked == [("faster-whisper", "provider:create_provider")]
    assert speech_probe._measured("openai") is None
