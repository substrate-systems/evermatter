"""The batched speech decode, through the installed faster-whisper and a model whose answers are planted.

Only what the model writes is invented. The library's own pipeline makes the windows, splits the model's
tokens into segments and drops what follows the last finished line, as it does with a real model. So these
tests also fail when a release of the library takes away what the decode builds on.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from _speech_terms import save_terms

from evermatter import extract, speech_terms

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
    #: The model stops after this line and asks for another read from its end: the window stays open.
    asks: bool = False
    #: The model writes the line without its end time, so the line is unfinished.
    cut: bool = False


class _Letters:
    def token_to_id(self, name: str) -> int:
        return EOT + NAMED.index(name)

    def encode(self, text: str, add_special_tokens: bool = False):
        return SimpleNamespace(ids=[ord(letter) for letter in text])

    def decode(self, ids: list[int]) -> str:
        return "".join(map(chr, ids))


class _Model:
    """Writes the lines it hears; where it hears none, a stock phrase, with confidence, as the real model does."""

    is_multilingual, n_mels, device, device_index = True, 1, "cuda", [0]

    def __init__(self, said: list[Said]) -> None:
        self.said = said
        self.prompts: list[list[int]] = []

    def encode(self, features, to_cpu: bool = False):
        return features

    def generate(self, features, prompts, **_options):
        import numpy as np

        self.prompts += prompts
        return [self._read(row[0]) for row in np.asarray(features)]

    def _read(self, frames):
        tokens: list[int] = []
        for line in self.said:
            inside = ((frames >= line.start + 1 - 0.001) & (frames < line.end + 1 - 0.001)).nonzero()[0]
            if not inside.size:
                continue
            end = TIMESTAMP_ZERO + (int(inside[-1]) + 1) // 2
            tokens += [TIMESTAMP_ZERO + int(inside[0]) // 2, *map(ord, f" {line.text}"), *([] if line.cut else [end])]
            if line.asks:
                tokens.append(end)
            if line.asks or line.cut:
                break
        silence = 0.1 if tokens else 0.95
        tokens = tokens or [TIMESTAMP_ZERO, *map(ord, " We'll be right back."), TIMESTAMP_ZERO + 25]
        return SimpleNamespace(sequences_ids=[tokens], scores=[-0.3], no_speech_prob=silence)


@pytest.fixture
def decode(monkeypatch: pytest.MonkeyPatch):
    """Decode a recording in which `speech` (seconds) is found and the model hears `said`; give the result and model."""
    import numpy as np
    from faster_whisper import transcribe as library

    monkeypatch.delenv(extract.ASR_LANGUAGE_ENV, raising=False)

    def run(speech: list[tuple[float, float]], said: list[Said], vault_root: Path | None = None):
        # A sample holds its own time plus one second, so a frame shows the model where it is; the engine pads with 0.
        audio = np.arange(int(speech[-1][1] * RATE), dtype=np.float32) / RATE + 1
        model = library.WhisperModel.__new__(library.WhisperModel)  # no weights: the answers are planted
        model.model = _Model(said)
        model.logger = library.get_logger()
        model.hf_tokenizer = _Letters()
        model.feature_extractor = _frames
        model.input_stride, model.frames_per_second, model.time_precision, model.max_length = 2, 100, 0.02, 448
        monkeypatch.setattr(extract, "_decode_audio_float32", lambda _path: audio)
        monkeypatch.setattr(extract, "_get_whisper", lambda: model)
        monkeypatch.setattr(
            library, "get_speech_timestamps",
            lambda *_args, **_options: [{"start": int(a * RATE), "end": int(b * RATE)} for a, b in speech],
        )
        result = extract._transcribe(Path("x.wav"), "audio", vault_root, timestamps=True, language="en", diarize=False)
        return result, model.model

    return run


@pytest.fixture
def transcribe(decode):
    """Transcribe a recording in which `speech` (seconds) is found and the model hears `said`."""

    def run(speech: list[tuple[float, float]], said: list[Said]):
        result, _model = decode(speech, said)
        return result.text.splitlines(), result.asr.unread_stretches

    return run


def _frames(audio):
    return audio[None, :: RATE // 100]


_frames.sampling_rate, _frames.chunk_length = RATE, 30


def test_words_after_the_model_stops_early_are_stored_in_order(transcribe) -> None:
    """Catches the rest of an open window that is lost, and a word said on both sides of the stop that is stored once."""
    lines, unread = transcribe(
        [(2, 12), (40, 50), (70, 90)],  # the first two share one engine window, with the silence cut out
        [
            Said(2, 7, "We will never", asks=True), Said(7, 12, "never sell the farm,"), Said(40, 44, "they said.", asks=True),
            Said(44, 50, "Then"), Said(70, 80, "it rained,", asks=True), Said(80, 90, "for days."),
        ],
    )

    assert lines == [
        "[0:02] We will never", "[0:07] never sell the farm,", "[0:40] they said.", "[0:44] Then",
        "[1:10] it rained,", "[1:20] for days.",
    ]
    assert unread == 0


def test_a_window_that_the_model_closed_is_not_read_again(transcribe) -> None:
    """Catches a second read of silence, which stores a sentence that nobody said."""
    lines, unread = transcribe([(0, 12), (60, 84)], [Said(0, 8, "Good morning."), Said(60, 84, "Goodbye.")])

    assert lines == ["[0:00] Good morning.", "[1:00] Goodbye."]
    assert unread == 0


def test_an_open_end_without_sure_text_is_marked_at_its_time_and_counted(transcribe) -> None:
    """Catches words for silence where the model did ask for another read, and a gap that nothing shows."""
    lines, unread = transcribe([(0, 12), (60, 84)], [Said(0, 4, "Good morning.", asks=True), Said(60, 84, "Goodbye.")])

    assert lines == ["[0:00] Good morning.", f"[0:04] {extract.UNREAD_SPEECH}", "[1:00] Goodbye."]
    assert unread == 1


def test_a_repeated_line_inside_a_second_read_is_kept(transcribe) -> None:
    """Catches a line that a filter drops from the middle of a read, with no mark."""
    no = " ".join(["No,"] * 24)
    lines, unread = transcribe(
        [(0, 28)],
        [
            Said(0, 10, "Who is for it?", asks=True), Said(10, 12, "Who is against?"), Said(12, 20, no),
            Said(20, 24, "Then it is rejected."),
        ],
    )

    assert lines == ["[0:00] Who is for it?", "[0:10] Who is against?", f"[0:12] {no}", "[0:20] Then it is rejected."]
    assert unread == 0


@pytest.mark.parametrize("before", [[], [Said(0, 6, "First.")]], ids=["alone", "after a finished line"])
def test_a_line_without_an_end_time_is_stored_once(transcribe, before: list[Said]) -> None:
    """Catches a line that is lost with the tokens the library drops, or stored again by every further read."""
    lines, unread = transcribe([(0, 20)], [*before, Said(6, 20, "And then we left.", cut=True)])

    assert [line.split(" ", 1)[1] for line in lines] == [*(said.text for said in before), "And then we left."]
    assert unread == 0


def test_a_sound_that_the_model_never_finishes_reading_ends_in_a_mark(transcribe) -> None:
    """Catches music or noise that gives one short line per read and would keep the engine busy to its end."""
    lines, unread = transcribe([(0, 28)], [Said(second, second + 1, f"la{second}", asks=True) for second in range(28)])

    *read, last = lines
    assert 1 < len(read) < 10
    assert last == f"[0:{len(read):02d}] {extract.UNREAD_SPEECH}" and unread == 1


def test_the_vault_s_speech_terms_reach_every_read_whole_and_the_sidecar_counts_them(decode, vault: Path) -> None:
    """Catches terms that never reach the batched decode or a second read, and a term that the library cuts in half."""
    # A planted token is one character, so the eleventh term passes the library's cut at half its 448-token context.
    listed = [f"Zarnowick Halvery {n}" for n in range(12)]
    save_terms(vault, listed)

    result, model = decode([(0, 12)], [Said(0, 4, "Good morning.", asks=True), Said(4, 12, "Zarnowick Halvery 3 here.")], vault)

    hint = ", ".join(listed[:10])
    sot_prev, sot = _Letters().token_to_id("<|startofprev|>"), _Letters().token_to_id("<|startoftranscript|>")
    assert len(model.prompts) == 2  # the first read, and the second read from where the model asked for one
    for prompt in model.prompts:
        assert prompt[0] == sot_prev and _Letters().decode(prompt[1 : prompt.index(sot)]) == f" {hint}"
    asr = result.asr
    assert (asr.terms, asr.terms_used, asr.terms_dropped) == ("applied", 10, 2)
    assert asr.terms_fingerprint == speech_terms.fingerprint(listed[:10])


def test_tokens_that_fail_the_check_for_reading_on_decode_the_file_sequentially_and_say_why(
    decode, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a faster-whisper release that changes its lines' tokens, which would fail every batched transcription."""
    from faster_whisper import transcribe as library

    split = library.WhisperModel._split_segments_by_timestamps

    def text_tokens_only(self, *args, **options):
        # A release whose lines keep only their text tokens: the timestamps that the check compares are gone.
        lines, seek, single_ending = split(self, *args, **options)
        begin = options["tokenizer"].timestamp_begin
        return [{**line, "tokens": [token for token in line["tokens"] if token < begin]} for line in lines], seek, single_ending

    sequential: list[dict] = []

    def transcribe(self, audio, **options):  # the library's sequential decoder, which the planted model cannot drive
        sequential.append(options)
        info = SimpleNamespace(language=options["language"], duration=12.0, duration_after_vad=12.0)
        return iter([SimpleNamespace(text=" Good morning.", start=0.0, end=4.0)]), info

    monkeypatch.setattr(library.WhisperModel, "_split_segments_by_timestamps", text_tokens_only)
    monkeypatch.setattr(library.WhisperModel, "transcribe", transcribe)

    result, model = decode([(0, 12)], [Said(0, 4, "Good morning.")])

    assert len(model.prompts) == 1  # the batched read ran, and its tokens failed the check
    assert [options["language"] for options in sequential] == ["en"]
    assert result.text.splitlines() == ["[0:00] Good morning."]
    assert (result.asr.decoding, result.asr.decoding_reason) == ("sequential", "token-check")
