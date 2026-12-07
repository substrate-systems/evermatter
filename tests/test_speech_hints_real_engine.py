"""Hint terms reach the real faster-whisper decode and leave each main window's language as it was.

Real pieces: the faster-whisper library's batched pipeline, its VAD and its language detector on the `base` model, on
the CPU, over the three-language fixture. The lean environment has no speech engine, so the module skips there.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("faster_whisper")
pytest.importorskip("av")

from evermatter import extract  # noqa: E402
from evermatter.speech_hints_catalogue import HintTerm  # noqa: E402

_FIXTURE = Path(__file__).parent / "fixtures" / "media-samples" / "speech-languages.ogg"


@pytest.fixture(autouse=True)
def _real_base_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_ASR_BACKEND", "faster-whisper")
    monkeypatch.setenv("EVERMATTER_ASR_DEVICE", "cpu")  # the claim is about the CPU's batched path; a GPU host must not change it
    monkeypatch.setattr(extract, "WHISPER_MODEL", "base")
    monkeypatch.setattr(extract, "_WHISPER", None)  # the module's cached model belongs to another test


@pytest.fixture
def decodes(monkeypatch: pytest.MonkeyPatch) -> tuple[list[extract._WindowDetections], list[str | None]]:
    """The per-window detection records and the `hotwords` the library's batched pipeline was given, one per decode."""
    from faster_whisper import BatchedInferencePipeline

    detections: list[extract._WindowDetections] = []
    hotwords: list[str | None] = []
    recording = extract._WindowDetections

    class _Recorded(recording):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            detections.append(self)

    transcribe = BatchedInferencePipeline.transcribe

    def spying(self, audio, **options):
        hotwords.append(options.get("hotwords"))
        return transcribe(self, audio, **options)

    monkeypatch.setattr(extract, "_WindowDetections", _Recorded)
    monkeypatch.setattr(BatchedInferencePipeline, "transcribe", spying)
    return detections, hotwords


def _main_window_languages(detections: extract._WindowDetections) -> list[str | None]:
    """The language the detector read for each main window; a continuation window is not one."""
    return [item["language"] for item in detections.items if item["round"] == 0]


def test_hints_reach_the_batched_decode_and_leave_the_main_window_languages_as_they_were(decodes) -> None:
    detections, hotwords = decodes
    terms = (HintTerm("Vantor Lumière", "recording"), HintTerm("Kestrel Labs", "recording"))

    for hints in ((), terms):
        segments, _engine = extract.FasterWhisperBackend().transcribe(_FIXTURE, multilingual=True, hints=hints)
        list(segments)

    without, with_hints = (_main_window_languages(record) for record in detections)
    assert hotwords == [None, "Vantor Lumière, Kestrel Labs"]
    assert {"de", "el", "fr"} <= set(without)
    assert with_hints == without
