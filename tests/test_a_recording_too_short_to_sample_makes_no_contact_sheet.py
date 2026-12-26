"""A recording shorter than one sampling interval makes no contact sheet, whatever ffmpeg does.

`selfqa.evidence.derive_contact_sheet` samples one frame every
``CONTACT_SHEET_FRAME_INTERVAL_SECS``. What ffmpeg's ``fps`` filter makes of a clip shorter than
that depends on its version: 9.0.1 rounds to the nearest frame, so it wrote nothing under about
half an interval and one frame above it, and 9.1 writes one frame for any clip. So the derivation
decides from the probed duration, before ffmpeg runs, and the manifest says the same on every host.

The ffmpeg here is a fake that DOES write a sheet, as ffmpeg 9.1 would, so a derivation that left
the call to ffmpeg would report a sheet. The real-ffmpeg twin is
``test_selfqa_evidence.py::test_real_ffmpeg_degrades_when_the_recording_is_too_short_to_sample``
(deep).

Closest existing test: in ``test_selfqa_evidence.py``,
``test_an_unprobeable_duration_degrades_instead_of_tiling_a_zero``, which fakes ffmpeg and the
probe the same way. It is not extended because that module is deep (``tests/tiers.txt``), and
this pin has to run on every change.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from personalclaw.selfqa import evidence as ev

pytestmark = pytest.mark.quick

_INTERVAL = ev.CONTACT_SHEET_FRAME_INTERVAL_SECS


@pytest.fixture()
def bundle(tmp_path: Path) -> Path:
    """A bundle holding a recording: its bytes are never read, the probe below is faked."""
    (tmp_path / ev.RECORDING_NAME).write_bytes(b"\x00\x00\x00\x18ftypmp42-recording-bytes")
    return tmp_path


def _fake_ffmpeg(monkeypatch, *, writes: bool) -> list[list[str]]:
    """An ffmpeg that exits 0 and, if *writes*, writes a non-empty sheet where it was told to, as
    ffmpeg 9.1 does even for a clip shorter than one interval. The calls it got."""
    calls: list[list[str]] = []

    def run(argv: list[str]) -> tuple[bool, str]:
        calls.append(argv)
        if writes:
            Path(argv[-1]).write_bytes(b"\x89PNG\r\n\x1a\n-a-sheet")
        return True, ""

    monkeypatch.setattr(ev, "ffmpeg_available", lambda **_: True)
    monkeypatch.setattr(ev, "_run_ffmpeg", run)
    return calls


@pytest.mark.parametrize("duration", [0.5, 2.0, _INTERVAL - 0.01])
def test_a_clip_shorter_than_one_interval_degrades_before_ffmpeg_runs(
    bundle: Path, monkeypatch, duration: float
) -> None:
    calls = _fake_ffmpeg(monkeypatch, writes=True)
    monkeypatch.setattr(ev, "probe_duration_secs", lambda _p: duration)

    deriv = ev.derive_contact_sheet(bundle)

    assert deriv.produced is False
    assert deriv.degraded_reason == ev._REASON_EMPTY_SHEET
    assert deriv.path == "" and deriv.name == ""
    assert calls == [], "the short clip was handed to ffmpeg, whose answer depends on its version"
    assert not (bundle / ev.CONTACT_SHEET_NAME).exists()
    manifest = ev.build_manifest(bundle, degradations=(deriv,))
    assert ev.KIND_CONTACT_SHEET not in manifest.kinds()
    assert [d["kind"] for d in manifest.degraded] == [ev.KIND_CONTACT_SHEET]


def test_a_clip_of_one_whole_interval_is_sampled(bundle: Path, monkeypatch) -> None:
    """The boundary on the other side: one full interval has a frame, so ffmpeg makes the sheet."""
    calls = _fake_ffmpeg(monkeypatch, writes=True)
    monkeypatch.setattr(ev, "probe_duration_secs", lambda _p: float(_INTERVAL))

    deriv = ev.derive_contact_sheet(bundle)

    assert deriv.produced is True, deriv.degraded_reason
    assert len(calls) == 1
    assert (bundle / ev.CONTACT_SHEET_NAME).stat().st_size > 0


def test_ffmpeg_that_writes_nothing_for_a_long_clip_degrades_with_its_own_reason(
    bundle: Path, monkeypatch
) -> None:
    """A clean exit that left no sheet is still no sheet, and it is not called a short clip."""
    _fake_ffmpeg(monkeypatch, writes=False)
    monkeypatch.setattr(ev, "probe_duration_secs", lambda _p: 60.0)

    deriv = ev.derive_contact_sheet(bundle)

    assert deriv.produced is False
    assert deriv.degraded_reason == ev._REASON_NO_SHEET_WRITTEN
    assert deriv.degraded_reason != ev._REASON_EMPTY_SHEET
    assert not (bundle / ev.CONTACT_SHEET_NAME).exists()
