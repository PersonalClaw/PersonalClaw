"""The Doctor's speech-model row: the model the microphone transcribes with, and whether it starts.

``speech.model`` names the bound speech-to-text model and fails when the microphone can't use it:
its provider is gone (its app was removed or switched off), it won't start (in its app's own
words, as measured: Faster Whisper in the desktop app, which can't install its library, says so),
it is stuck on recordings that haven't finished (``stt.runs.stuck``, the microphone's own fast
answer), or its last recording ran out of time (``stt.runs.last_timeout``). Speech-to-text
switched off, or no model chosen, passes: nothing is broken, and the microphone says what to
change.

The row only reads. It never imports a model's library, starts its app or fetches its weights:
whether a model can run is the app's last measured answer (the availability check runs in a
child process, ``providers.availability``), else the provider's own ``is_available()``, which the
SDK holds to a cheap check of what is installed, asked off the gateway's loop and bounded by
:data:`ASK_WITHIN_S`.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from personalclaw.resilience.doctor import DoctorContext, Probe, ProbeResult

#: How long the provider may take to say whether it is installed.
ASK_WITHIN_S = 15.0
#: Where the owner picks another speech model.
PICK_ANOTHER = "pick another speech model in Settings → Models & Providers → Models"


def _bound() -> tuple[bool, str, Any, str]:
    """``(enabled, ref, provider, model)`` for the microphone's model; the provider is ``None``
    when the ref names none that is registered."""
    from personalclaw.providers.use_cases import (
        active_model_refs,
        load_use_case_settings,
        split_ref,
        use_case_enabled,
    )
    from personalclaw.stt.registry import provider_named

    if not use_case_enabled("stt", load_use_case_settings("stt")):
        return False, "", None, ""
    refs = active_model_refs("stt")
    parsed = split_ref(refs[0]) if refs else None
    if not parsed:
        return True, "", None, ""
    return True, refs[0], provider_named(parsed[0]), parsed[1]


def _measured(app: str) -> tuple[str, str] | None:
    """``(state, reason)``: the last availability measured for the app named *app*, or ``None``
    when it is no app's, or none was measured. A peek: it schedules no measurement."""
    from personalclaw.providers.availability import get_availability_board
    from personalclaw.providers.registry import get_provider_registry

    records = get_provider_registry().list_for_app(app)
    if not records:
        return None
    record = next(
        (r for r in records if "stt" in (getattr(r.provider_config, "capabilities", None) or [])),
        records[0],
    )
    answer = get_availability_board().peek(record.name, record.provider_config.implementation)
    return (answer.state, answer.reason) if answer is not None else None


async def _wont_start(provider: Any, app: str) -> str | None:
    """Why the model can't run here (``""`` when nobody says why), or ``None`` when it can."""
    from personalclaw.providers.availability import UNAVAILABLE, UNAVAILABLE_WITHOUT_REASON
    from personalclaw.transcribe import call_provider

    measured = await asyncio.to_thread(_measured, app)
    if measured is not None and measured[0] == UNAVAILABLE:
        return measured[1] or UNAVAILABLE_WITHOUT_REASON
    ready = await asyncio.wait_for(call_provider(provider, "is_available"), timeout=ASK_WITHIN_S)
    if ready:
        return None
    reason = await asyncio.wait_for(
        call_provider(provider, "unavailable_reason"), timeout=ASK_WITHIN_S
    )
    return str(reason or "").strip()


def _fail(detail: str, evidence: dict[str, Any], remedy: str) -> ProbeResult:
    from personalclaw.resilience.doctor import ProbeResult

    return ProbeResult(ok=False, detail=detail, evidence=evidence, remedy=remedy)


async def probe_speech_model(ctx: DoctorContext) -> ProbeResult:
    """``speech.model``: the microphone's model, and the first reason it can't transcribe."""
    from personalclaw.resilience.doctor import ProbeResult
    from personalclaw.stt import runs
    from personalclaw.transcribe import IN_PROCESS_AT_ONCE, busy_sentence, said_span

    enabled, ref, provider, model = await asyncio.to_thread(_bound)
    if not enabled:
        return ProbeResult(ok=True, detail="Speech-to-text is off.")
    if not ref:
        return ProbeResult(ok=True, detail="No speech model is chosen.")
    evidence: dict[str, Any] = {"model": ref}
    if provider is None:
        return _fail(
            f"{ref} has no provider: its app isn't installed, or is off.",
            evidence,
            f"No automatic fix — turn its app on in Settings → Apps & Packs → Apps, or "
            f"{PICK_ANOTHER}.",
        )
    name = f"{getattr(provider, 'display_name', '') or ref.split(':')[0]} {model}"
    try:
        reason = await _wont_start(provider, ref.split(":", 1)[0])
    except asyncio.TimeoutError:
        return _fail(
            f"{name} didn't say whether it can run within {said_span(ASK_WITHIN_S)}.",
            evidence,
            f"No automatic fix — restart PersonalClaw (`personalclaw restart`), or "
            f"{PICK_ANOTHER}.",
        )
    if reason is not None:
        return _fail(
            f"{name} won't start: {reason or 'its provider does not say why.'}",
            {**evidence, "reason": reason},
            f"No automatic fix — {PICK_ANOTHER}, or do what the reason says.",
        )
    stuck = runs.stuck()
    if stuck >= IN_PROCESS_AT_ONCE:
        return _fail(
            f"{name}: {busy_sentence(stuck)}", {**evidence, "stuck": stuck}, busy_sentence(stuck)
        )
    last = runs.last_timeout()
    if last and last.get("model") == f"{getattr(provider, 'name', '')}:{model}":
        return _fail(
            f"{name}'s last recording ran out of time after {said_span(last['deadline'])}.",
            {**evidence, "last_timeout": last},
            f"No automatic fix — try a shorter recording, or {PICK_ANOTHER}.",
        )
    return ProbeResult(ok=True, detail=f"{name} can run.", evidence=evidence)


def speech_probes() -> list[Probe]:
    """The row, as the Doctor registers it."""
    from personalclaw.resilience.doctor import Probe, Tier

    return [Probe("speech.model", "speech", Tier.CAPABILITY, probe_speech_model, "Speech model")]
