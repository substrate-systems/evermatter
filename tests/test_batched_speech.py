"""The batched speech decode, through the installed faster-whisper and a model whose answers are planted.

Only what the model hears is invented. The library's own pipeline makes the windows, splits the model's
tokens into segments and drops what follows the last timestamp, as it does with a real model.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import extract

faster_whisper = pytest.importorskip("faster_whisper")  # only the `media` extra installs the speech engine

RATE = 16000
EOT = 0x110000  # a planted text token is a character's own code, so every special token sits above them
NAMED = [
    "<|endoftext|>", "<|startoftranscript|>", "<|en|>", "<|translate|>", "<|transcribe|>", "<|startoflm|>",
    "<|startofprev|>", "<|nospeech|>", "<|notimestamps|>",
]
TIMESTAMP_ZERO = EOT + len(NAMED)


@dataclass(frozen=True)
class Said:
    """A line that the model hears from `start` to `end` seconds of the recording."""

    start: float
    end: float
    text: str
    #: The model writes the line although it takes the sound for silence.
    noise: bool = False


class _Letters:
    def token_to_id(self, name: str) -> int:
        return EOT + NAMED.index(name)

    def encode(self, text: str, add_special_tokens: bool = False):
        return SimpleNamespace(ids=[ord(letter) for letter in text])

    def decode(self, ids: list[int]) -> str:
        return "".join(map(chr, ids))


class _OneLinePerRead:
    """A model that writes the first line it hears and then stops on an open timestamp, with the rest unread."""

    is_multilingual, n_mels, device, device_index = True, 1, "cuda", [0]

    def __init__(self, said: list[Said]) -> None:
        self.said = said

    def encode(self, features, to_cpu: bool = False):
        return features

    def generate(self, features, prompts, **_options):
        import numpy as np

        return [self._read(row[0]) for row in np.asarray(features)]

    def _read(self, frames):
        heard = []
        for line in self.said:
            inside = ((frames >= line.start + 1 - 0.001) & (frames < line.end + 1 - 0.001)).nonzero()[0]
            if inside.size:
                heard.append((TIMESTAMP_ZERO + int(inside[0]) // 2, TIMESTAMP_ZERO + (int(inside[-1]) + 1) // 2, line))
        if not heard:
            return SimpleNamespace(sequences_ids=[[TIMESTAMP_ZERO]], scores=[-0.1], no_speech_prob=0.1)
        start, end, line = heard[0]
        tokens = [start, *map(ord, f" {line.text}"), end, *([end] if len(heard) > 1 else [])]
        score, silence = (-2.0, 0.9) if line.noise else (-0.1, 0.1)
        return SimpleNamespace(sequences_ids=[tokens], scores=[score], no_speech_prob=silence)


@pytest.fixture
def transcribe(monkeypatch: pytest.MonkeyPatch):
    """Transcribe a recording in which `speech` (seconds) is found and the model hears `said`."""
    import numpy as np
    from faster_whisper import transcribe as library
    from faster_whisper import vad

    monkeypatch.delenv(extract.ASR_LANGUAGE_ENV, raising=False)

    def run(speech: list[tuple[float, float]], said: list[Said]):
        # A sample holds its own time plus one second, so a frame shows the model where it is; the engine pads with 0.
        audio = np.arange(int(speech[-1][1] * RATE), dtype=np.float32) / RATE + 1
        model = library.WhisperModel.__new__(library.WhisperModel)  # no weights: the answers are planted
        model.model = _OneLinePerRead(said)
        model.logger = library.get_logger()
        model.hf_tokenizer = _Letters()
        model.feature_extractor = _frames
        model.input_stride, model.frames_per_second, model.time_precision, model.max_length = 2, 100, 0.02, 448
        monkeypatch.setattr(extract, "_decode_audio_float32", lambda _path: audio)
        monkeypatch.setattr(extract, "_get_whisper", lambda: model)
        for module in (vad, library):  # each holds the function by name
            monkeypatch.setattr(
                module, "get_speech_timestamps",
                lambda *_args, **_options: [{"start": int(a * RATE), "end": int(b * RATE)} for a, b in speech],
            )
        return extract._transcribe(Path("x.wav"), "audio", timestamps=True, language="en", diarize=False)

    return run


def _frames(audio):
    return audio[None, :: RATE // 100]


_frames.sampling_rate, _frames.chunk_length = RATE, 30


def test_words_after_the_model_stops_early_are_stored_once_and_in_order(transcribe) -> None:
    """Catches a window whose end is never read: the model stops early, and the library's pipeline goes on to the next."""
    result = transcribe(
        [(2, 12), (40, 50), (70, 90)],  # the first two share one engine window, with the silence cut out
        [
            Said(2, 7, "We will not"), Said(7, 12, "sell the farm,"), Said(40, 44, "they said."), Said(44, 50, "Then"),
            Said(70, 80, "it rained,"), Said(80, 90, "for days."),
        ],
    )

    assert result.text.splitlines() == [
        "[0:02] We will not", "[0:07] sell the farm,", "[0:40] they said.", "[0:44] Then",
        "[1:10] it rained,", "[1:20] for days.",
    ]
    assert (result.asr.unread_stretches, result.asr.duration_seconds, result.asr.speech_seconds) == (0, 90.0, 40.0)


@pytest.mark.parametrize(
    "said",
    [
        pytest.param([Said(0, 4, "Good morning.")], id="the model writes nothing"),
        pytest.param([Said(0, 4, "Good morning."), Said(4, 12, "Thank you.", noise=True)], id="the model invents a line"),
    ],
)
def test_speech_that_never_gives_text_is_marked_at_its_time_and_counted(transcribe, said: list[Said]) -> None:
    result = transcribe([(0, 12), (60, 84)], [*said, Said(60, 84, "Goodbye.")])

    assert result.text.splitlines() == ["[0:00] Good morning.", f"[0:04] {extract.UNREAD_SPEECH}", "[1:00] Goodbye."]
    assert result.asr.unread_stretches == 1


def test_a_sound_that_the_model_never_finishes_reading_ends_in_a_mark(transcribe) -> None:
    """Catches music or noise that gives one short line per read and would keep the engine busy to its end."""
    result = transcribe([(0, 28)], [Said(second, second + 1, f"la{second}") for second in range(28)])

    *lines, last = result.text.splitlines()
    assert 1 < len(lines) < 10
    assert last == f"[0:{len(lines):02d}] {extract.UNREAD_SPEECH}" and result.asr.unread_stretches == 1
