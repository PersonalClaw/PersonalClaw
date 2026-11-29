"""The microphone's transcriptions, each held to a deadline that scales with its clip.

``POST /api/stt/transcribe`` hands every clip here (:func:`transcribe_clip`). The run is keyed by
the clip's digest and the model it runs on, and outlives the request that started it: a request
waits for it until its deadline (``transcribe.transcription_deadline``) and then answers
:class:`TooSlow`, while the run goes on. A retry of the same clip waits on that run again, with a
fresh deadline, or takes its transcript if it finished after the first request stopped waiting; a
failed run is forgotten at once, so a retry runs it anew.

A remote model's run is stopped at :data:`RUN_DEADLINES` of its clip's deadlines (its await is
cancellable). An in-process model's run lasts as long as its thread (``transcribe.call_provider``:
a thread can't be stopped), so a run still going past its deadline is a stuck one: once
``IN_PROCESS_AT_ONCE`` of them are, a new clip is answered at once with :class:`Busy`, never left
to wait for a slot, and the Doctor says the same (:func:`stuck`).

Nothing of a clip outlives its run but its words. Each run owns its clip's file and removes it
when it ends (a retry's copy of a clip already running is removed at once), and a finished run
keeps only its transcript's text, for :data:`KEEP_S`, in memory: never written, never logged, and
dropped when the gateway stops (:func:`forget`). The last clip that ran out of time is recorded
(:func:`last_timeout`) for the Doctor, until a later run of the same model succeeds.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
import weakref
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: How long a transcript that finished after its request stopped waiting is kept for a retry.
KEEP_S = 300.0
#: A remote run is stopped at this many of its clip's deadlines, so two retries can pick it up.
RUN_DEADLINES = 3


class TooSlow(Exception):
    """A clip's transcription did not finish within its deadline; the message says so."""


class Busy(Exception):
    """The in-process model is stuck on earlier clips, so this one did not start; the message
    says so."""


@dataclass
class _Run:
    task: asyncio.Task | None
    model: str
    deadline: float
    in_process: bool
    #: Its first request stopped waiting while it still ran.
    overdue: bool = False
    #: Once it has finished: its transcript's words, and nothing else.
    kept: Any = None


_runs: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, _Run]] = (
    weakref.WeakKeyDictionary()
)
_last_timeout: dict[str, Any] | None = None


def last_timeout() -> dict[str, Any] | None:
    """The last clip that ran out of time: ``{"model", "deadline", "at"}``, or ``None``."""
    return dict(_last_timeout) if _last_timeout else None


def stuck() -> int:
    """How many in-process runs on this loop are still going past their deadline."""
    try:
        runs = _runs.get(asyncio.get_running_loop(), {})
    except RuntimeError:
        return 0
    return sum(1 for r in runs.values() if r.in_process and r.overdue and r.task is not None)


def forget() -> None:
    """Drop every kept transcript and run record on this loop (the gateway is stopping)."""
    with contextlib.suppress(RuntimeError):
        _runs.pop(asyncio.get_running_loop(), None)


def _bound_model() -> tuple[Any, str]:
    """``(provider, "provider:model")`` the microphone transcribes with, or ``(None, "")``."""
    from personalclaw.stt.registry import active_stt

    resolved = active_stt()
    if resolved is None:
        return None, ""
    provider, model = resolved
    return provider, f"{getattr(provider, 'name', '')}:{model}"


def _remove(path: str) -> None:
    with contextlib.suppress(OSError):
        os.unlink(path)


async def _run_clip(path: str, bias_terms: list[str] | None, ceiling: float | None):
    from personalclaw.transcribe import transcribe_audio_detailed

    try:
        return await asyncio.wait_for(
            transcribe_audio_detailed(path, bias_terms=bias_terms), timeout=ceiling
        )
    finally:
        _remove(path)


def _ended(loop: asyncio.AbstractEventLoop, key: str, run: _Run) -> None:
    """A run's end: its words are kept a while for a retry, and clear the Doctor's record of a
    timeout on its model; a failure is forgotten at once."""
    global _last_timeout
    from personalclaw.stt.provider import TranscriptResult

    runs = _runs.get(loop, {})
    task, run.task = run.task, None
    if task is None or task.cancelled() or task.exception() is not None:
        if runs.get(key) is run:
            runs.pop(key, None)
        return
    heard = task.result()
    run.kept = TranscriptResult(text=heard.text, language=heard.language, duration=heard.duration)
    if _last_timeout and _last_timeout.get("model") == run.model:
        _last_timeout = None
    loop.call_later(KEEP_S, lambda: runs.get(key) is run and runs.pop(key, None))


def _start_or_join(
    path: str, key: str, model: str, deadline: float, bias_terms: list[str] | None, provider: Any
) -> _Run:
    from personalclaw.transcribe import IN_PROCESS_AT_ONCE, busy_sentence, runs_in_process

    loop = asyncio.get_running_loop()
    runs = _runs.setdefault(loop, {})
    run = runs.get(key)
    if run is not None and (run.task is not None or run.kept is not None):
        _remove(path)  # the run already going has its own copy of this clip
        return run
    in_process = provider is not None and runs_in_process(provider)
    if in_process and stuck() >= IN_PROCESS_AT_ONCE:
        _remove(path)
        raise Busy(busy_sentence(stuck()))
    ceiling = None if in_process else deadline * RUN_DEADLINES
    task = loop.create_task(_run_clip(path, bias_terms, ceiling))
    run = runs[key] = _Run(task=task, model=model, deadline=deadline, in_process=in_process)
    task.add_done_callback(lambda _t: _ended(loop, key, run))
    return run


def _digest(path: str) -> str:
    import hashlib

    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


async def transcribe_clip(
    path: str,
    *,
    seconds: float | None,
    size: int,
    bias_terms: list[str] | None = None,
):
    """The ``TranscriptResult`` for the clip at *path* (owned by the run from here on), or
    :class:`TooSlow` once its deadline passes, or :class:`Busy` at once when the in-process model
    is stuck on earlier clips; a provider's ``SttError`` comes through as is.

    A run is the clip on its model: a retry after the owner picked another model runs anew."""
    global _last_timeout
    from personalclaw.transcribe import timeout_sentence, transcription_deadline

    # Until a run owns the file, anything that fails takes the clip with it.
    try:
        digest = await asyncio.to_thread(_digest, path)
        provider, model = _bound_model()
        deadline = transcription_deadline(seconds, size)
        run = _start_or_join(path, f"{model}|{digest}", model, deadline, bias_terms, provider)
    except BaseException:
        _remove(path)
        raise
    if run.kept is not None:
        return run.kept
    task = run.task
    if task is None:  # a run is made with its task and ends with its words: never neither
        raise RuntimeError("a transcription run with neither its task nor its words")
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=deadline)
    except asyncio.TimeoutError:
        if run.task is not None:
            run.overdue = True
        _last_timeout = {"model": run.model, "deadline": deadline, "at": time.time()}
        logger.warning(
            "STT transcription of a %d-byte clip passed its %.1f s deadline", size, deadline
        )
        raise TooSlow(timeout_sentence(deadline, provider)) from None
