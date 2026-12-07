"""The language check reads the speech windows that the default decode reads.

Real pieces: the faster-whisper library's VAD and language detector on the `base` model, on the CPU.
The lean environment has no speech engine, so the module skips there.
"""

from __future__ import annotations

import wave
from pathlib import Path

import pytest

pytest.importorskip("faster_whisper")
np = pytest.importorskip("numpy")
pytest.importorskip("av")

from evermatter import extract, onnx_asr_runtime  # noqa: E402

_FIXTURE = Path(__file__).parent / "fixtures" / "media-samples" / "speech-languages.ogg"
_RATE = 16000
_PAUSE_SECONDS = 0.5


@pytest.fixture(autouse=True)
def _real_base_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_ASR_BACKEND", "faster-whisper")
    monkeypatch.setattr(extract, "WHISPER_MODEL", "base")
    monkeypatch.setattr(extract, "_WHISPER", None)  # the module's cached model belongs to another test


def _languages(windows: list[dict]) -> set[str]:
    return {window["language"] for window in windows}


def test_the_check_finds_each_language_of_the_recording_as_the_default_decode_cuts_it() -> None:
    windows, _report = extract.detect_language_windows(_FIXTURE)

    assert {"de", "el", "fr"} <= _languages(windows)


def test_a_recording_with_short_pauses_between_languages_is_not_read_as_one_window(tmp_path: Path) -> None:
    """The fixture's speech pieces joined by half-second pauses made one speech piece, which the check read as one language."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    audio = onnx_asr_runtime.decode_audio(_FIXTURE, _RATE)
    spoken = get_speech_timestamps(audio, VadOptions(min_silence_duration_ms=500, speech_pad_ms=0))
    pause = np.zeros(int(_PAUSE_SECONDS * _RATE), dtype=np.float32)
    pieces = []
    for piece in spoken:
        pieces += [audio[piece["start"] : piece["end"]], pause]
    joined = tmp_path / "joined.wav"
    with wave.open(str(joined), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(_RATE)
        out.writeframes((np.clip(np.concatenate(pieces), -1.0, 1.0) * 32767).astype("<i2").tobytes())

    windows, _report = extract.detect_language_windows(joined)

    assert len(windows) > 1
    assert {"de", "el", "fr"} <= _languages(windows)
