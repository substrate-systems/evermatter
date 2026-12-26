"""Decide from two short samples of a recording's speech whether a transcript belongs to it.

`sample_recording` reads two 30-second windows of an original and gives each to the
speech engine that would transcribe the recording. `match_transcript` compares those
words with one transcript, timed or untimed, and says whether the two belong together
and whether the transcript's text can stand in for the recording's own. Neither reads
the vault: the caller supplies the transcript's text and takes the verdict.

A sample fits a transcript when the word triples it shares with one stretch of the
transcript make up a set share of its own. Triples carry order, so the common
vocabulary of one topic or one speaker does not fit. Both samples must fit, in order,
and for a timed transcript at one offset from the recording.
"""

from __future__ import annotations

import bisect
import logging
import statistics
import struct
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from . import bm25, media_models, media_open, semantic_segments

log = logging.getLogger(__name__)

#: A sample is thirty seconds of audio: long enough for a stretch of connected speech,
#: short enough that two of them cost a small part of transcribing the recording.
SAMPLE_SECONDS = 30.0

#: Where the windows begin, as fractions of the recording: past an opening that other
#: episodes share, and apart enough that a stretch repeated in the transcript is not both.
SAMPLE_POSITIONS = (1 / 3, 2 / 3)

#: Shortest recording whose two windows neither overlap nor run past the end.
MIN_RECORDING_SECONDS = SAMPLE_SECONDS * (len(SAMPLE_POSITIONS) + 1)

#: Words in one triple. Two words recur in any text of one language; three carry a phrase.
TRIPLE_WORDS = 3


class Sample(NamedTuple):
    """The words an engine heard in one window and the recording time of each."""

    words: tuple[str, ...]
    times: tuple[float, ...]

    @property
    def start(self) -> float:
        return self.times[0] if self.times else 0.0

    @classmethod
    def of(cls, start: float, text: str, seconds: float = SAMPLE_SECONDS) -> Sample:
        """A sample from raw text, spread evenly over `seconds` from `start`."""
        words = tuple(bm25.tokenize(text, query=True))
        return cls(words, tuple(start + seconds * at / len(words) for at in range(len(words))))


class RecordingSamples(NamedTuple):
    first: Sample
    second: Sample
    duration: float


class Match(NamedTuple):
    """`matches`: both samples fit the transcript, in order and, when timed, at one offset.

    `offset`: seconds the transcript's times run ahead of the recording, for a timed
    transcript that matches; None otherwise. `supplies`: the transcript's text can be
    the recording's text, because it is timed, its times fit the recording from end to
    end, and no gap between cues could hide speech.
    """

    matches: bool
    offset: float | None
    supplies: bool


NO_MATCH = Match(False, None, False)


class _Stretch(NamedTuple):
    """Where a sample sits in a transcript: its share of triples, the transcript word that the
    sample's first word aligns to, and the (transcript word, sample word) pairs that matched."""

    share: float
    position: int
    pairs: tuple[tuple[int, int], ...]


# --- Sampling ------------------------------------------------------------------------


def sample_recording(
    path: Path, *, transcriber=None, shortest: float = MIN_RECORDING_SECONDS
) -> RecordingSamples | None:
    """Two samples of the recording at `path`, or None when it is shorter than `shortest` seconds or cannot be read.

    An original that cannot be decoded, or an engine that reports its own failure on a window, ends the
    comparison with None and a warning, so the recording is transcribed as if no transcript existed. A busy
    engine or a memory stop is not a failure of the comparison: it propagates, as it does while transcribing.
    Any other exception is a defect and propagates to the worker, which logs it as an error (D7).
    """
    from . import extract

    try:
        windows = _read_windows(path, max(shortest, MIN_RECORDING_SECONDS))
    except _unreadable_errors() as error:
        log.warning("transcript comparison: %s cannot be decoded (%s)", path.name, error)
        return None
    if windows is None:
        return None
    duration, audio_windows = windows
    samples: list[Sample] = []
    with tempfile.TemporaryDirectory(prefix="transcript-match-") as scratch:
        try:
            engine = transcriber if transcriber is not None else extract.get_transcriber()
            for index, (start, audio) in enumerate(audio_windows):
                window_file = Path(scratch) / f"window-{index}.wav"
                _write_float_wav(window_file, audio, _sample_rate())
                segments, _label = engine.transcribe(window_file)
                samples.append(_sample_of(start, list(segments)))
        except engine_failures() as error:
            log.warning("transcript comparison: the speech engine failed on a sample of %s (%s)", path.name, error)
            return None
    return RecordingSamples(samples[0], samples[1], duration)


def engine_failures() -> tuple[type[BaseException], ...]:
    """The failures that a speech engine reports as its own: none installed or allowed, a language it cannot
    hear, or a compute runtime that fails. Transcription reports each of them to a person, so a sample that
    meets one is expected (D7). A busy engine and a memory stop are not among them: they return the job.
    """
    from . import asr_runtime, extract

    return (
        extract.ExtractionUnavailable,
        extract.EngineDisabled,
        extract.UnsupportedLanguage,
        extract.MultilingualUnsupported,
        asr_runtime.ASRComputeRuntimeError,
    )


def _sample_of(window_start: float, segments) -> Sample:
    """The sample for one window: each segment's words spread over the time the engine gave it."""
    words: list[str] = []
    times: list[float] = []
    for segment in segments:
        heard = bm25.tokenize(segment.text, query=True)
        span = max(segment.end - segment.start, 0.0)
        words += heard
        times += [window_start + segment.start + span * at / len(heard) for at in range(len(heard))]
    return Sample(tuple(words), tuple(times))


def samples_of_text(text: str, duration: float | None = None) -> RecordingSamples | None:
    """The two samples of a recording whose published text is `text`, read from its timed lines.

    A recording's own text stands in for its speech once it is published, so a transcript that arrives
    later is compared without decoding the recording again. Each sample is the words of the cues that
    start inside the window, each word timed within its cue. None when the text has no timed lines or is
    too short for two windows. `duration` defaults to where the last cue starts.
    """
    cues = semantic_segments.parse_timed_lines(text)
    if not cues:
        return None
    duration = duration if duration is not None else cues[-1].ts
    if duration < MIN_RECORDING_SECONDS:
        return None
    samples = []
    for position in SAMPLE_POSITIONS:
        start = duration * position
        words: list[str] = []
        times: list[float] = []
        for at, cue in enumerate(cues):
            if not start <= cue.ts < start + SAMPLE_SECONDS:
                continue
            end = cues[at + 1].ts if at + 1 < len(cues) else cue.ts
            heard = bm25.tokenize(cue.text, query=True)
            words += heard
            times += [cue.ts + (end - cue.ts) * step / len(heard) for step in range(len(heard))]
        samples.append(Sample(tuple(words), tuple(times)))
    return RecordingSamples(samples[0], samples[1], duration)


def _sample_rate() -> int:
    return media_models.model_spec("speech")["sample_rate"]


def _unreadable_errors() -> tuple[type[BaseException], ...]:
    try:
        import av
    except ImportError:  # no decoder: every original is unreadable
        return (ImportError, OSError, ValueError)
    return (av.error.FFmpegError, OSError, ValueError)


def _read_windows(path: Path, shortest: float) -> tuple[float, list[tuple[float, object]]] | None:
    """(duration, [(window start, mono float32 samples)]) from the middle of the original, or None.

    Each window is found by seeking and decoding only that stretch, so the cost does not grow
    with the recording's length.
    """
    import av
    import numpy as np

    rate = _sample_rate()
    with media_open.open_media(path) as container:
        if not container.streams.audio:
            return None
        stream = container.streams.audio[0]
        duration = _duration_seconds(container, stream)
        if duration is None or duration < shortest:
            return None
        windows = []
        for position in SAMPLE_POSITIONS:
            start = duration * position
            container.seek(int(start / stream.time_base), stream=stream)
            resampler = av.AudioResampler(format="fltp", layout="mono", rate=rate)
            pieces: list = []
            first_time: float | None = None
            gathered = 0
            for frame in container.decode(stream):
                if frame.time is None or frame.time + frame.samples / frame.sample_rate <= start:
                    continue
                if first_time is None:
                    first_time = frame.time
                for resampled in resampler.resample(frame):
                    pieces.append(resampled.to_ndarray()[0])
                    gathered += resampled.samples
                if gathered >= (SAMPLE_SECONDS + start - first_time) * rate:
                    break
            if not pieces:
                return None
            audio = np.concatenate(pieces).astype(np.float32)
            skip = max(0, round((start - first_time) * rate))
            audio = audio[skip : skip + round(SAMPLE_SECONDS * rate)]
            if not audio.size:
                return None
            windows.append((start, audio))
    return duration, windows


def _duration_seconds(container, stream) -> float | None:
    import av

    if container.duration is not None:
        return container.duration / av.time_base
    if stream.duration is not None and stream.time_base is not None:
        return float(stream.duration * stream.time_base)
    return None


def _write_float_wav(path: Path, audio, rate: int) -> None:
    """A mono 32-bit float WAV, so loud samples reach the engine as the decoder gave them."""
    data = audio.astype("<f4").tobytes()
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + len(data), b"WAVE", b"fmt ", 16, 3, 1, rate, rate * 4, 4, 32, b"data", len(data),
    )  # fmt: skip
    path.write_bytes(header + data)


# --- Scoring -------------------------------------------------------------------------

#: Words an engine must have heard in a sample for it to say anything about a transcript.
#: Set from the thinnest windows of real speech that still held a connected passage;
#: music, silence and an engine looping on one phrase fall below it.
MIN_WORDS = 15

#: The share of a sample's triples that must occur together in one stretch of the transcript.
#: Set on real recordings and their own subtitles, between the strongest share that any other
#: transcript reached and the weakest that the right one reached, over engines of different size.
MATCH_SHARE = 0.25

#: How far the transcript's stretch may run beyond the sample, as a multiple of the sample's
#: own triples. It absorbs words an engine drops or adds; on real speech the result did not
#: move across a wide range of this value.
STRETCH_SLACK = 2

#: Seconds. The offsets of the two stretches may differ by no more than this. Set between the
#: spread that a recording's own subtitles showed and the spread that a second reading of the
#: same text by another reader showed: two readers keep a steady offset only while they keep one pace.
OFFSET_AGREEMENT = 2.0

#: Seconds. A transcript supplies the recording's text only if its offset is within this: a few
#: seconds, set from the offsets that real subtitles showed against the speech engine's times.
SUPPLY_OFFSET = 3.0

#: Seconds. The first cue must start within this of the recording's start, and the last cue within
#: this of its end. Set from where real subtitle files begin and end.
END_TOLERANCE = 15.0

#: Seconds between two cue starts above which speech may lie unwritten. Set from the spacing of
#: cues in real subtitles of continuous speech, where most cues start within a few seconds of the last.
GAP_BOUND = 20.0


def match_transcript(first: Sample, second: Sample, transcript: str, duration: float) -> Match:
    """Whether `transcript` belongs to the recording that gave `first` and `second`.

    `transcript` is one text. A text with `[m:ss]` cue markers is timed; any other is not.
    `duration` is the recording's length in seconds, for the check that a transcript's cues
    reach both ends.
    """
    cues = semantic_segments.parse_timed_lines(transcript)
    if cues:
        cue_words = [bm25.tokenize(cue.text, query=True) for cue in cues]
        words = [word for group in cue_words for word in group]
    else:
        cue_words = []
        words = bm25.tokenize(transcript, query=True)
    index = _triple_index(words)
    stretches = [_locate(sample, index) for sample in (first, second)]
    if any(stretch is None for stretch in stretches):
        return NO_MATCH
    early, late = stretches
    if late.position <= early.position:
        return NO_MATCH
    if not cues:
        return Match(True, None, False)
    clock = _WordClock(cues, cue_words)
    offsets = [
        statistics.median(clock.time_of(where) - sample.times[at] for where, at in stretch.pairs)
        for stretch, sample in zip(stretches, (first, second), strict=True)
    ]
    if abs(offsets[0] - offsets[1]) > OFFSET_AGREEMENT:
        return NO_MATCH
    offset = (offsets[0] + offsets[1]) / 2
    return Match(True, offset, _supplies(cues, offsets, duration))


def _triples(words: Iterable[str]) -> list[tuple[str, ...]]:
    words = list(words)
    return [tuple(words[at : at + TRIPLE_WORDS]) for at in range(len(words) - TRIPLE_WORDS + 1)]


def _triple_index(words: list[str]) -> dict[tuple[str, ...], list[int]]:
    index: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for at, triple in enumerate(_triples(words)):
        index[triple].append(at)
    return index


def _locate(sample: Sample, index: dict[tuple[str, ...], list[int]]) -> _Stretch | None:
    """The best stretch for `sample` in a transcript's triple `index`, or None when it fits nowhere.

    A triple counts as often as the sample holds it, so a sample that loops on one phrase
    cannot fit on the strength of a transcript that holds the phrase once.
    """
    own = _triples(sample.words)
    if len(sample.words) < MIN_WORDS or not own:
        return None
    wanted = Counter(own)
    first_at: dict[tuple[str, ...], int] = {}
    for at, triple in enumerate(own):
        first_at.setdefault(triple, at)
    hits = sorted((where, triple) for triple in wanted for where in index.get(triple, ()))
    span = STRETCH_SLACK * len(own)
    inside: Counter = Counter()
    shared = 0
    best = (0, 0, 0)  # shared triples, first and last hit of the window
    left = 0
    for right, (where, triple) in enumerate(hits):
        inside[triple] += 1
        shared += inside[triple] <= wanted[triple]
        while where - hits[left][0] >= span:
            gone = hits[left][1]
            shared -= inside[gone] <= wanted[gone]
            inside[gone] -= 1
            left += 1
        if shared > best[0]:
            best = (shared, left, right)
    share = best[0] / len(own)
    if share < MATCH_SHARE:
        return None
    pairs = tuple((where, first_at[triple]) for where, triple in hits[best[1] : best[2] + 1])
    position = round(statistics.median(where - at for where, at in pairs))
    return _Stretch(share, position, pairs)


class _WordClock:
    """The time of a word in a timed transcript, from the cue that holds it."""

    def __init__(self, cues, cue_words: list[list[str]]) -> None:
        self._cues = cues
        self._first_word = []
        total = 0
        for group in cue_words:
            self._first_word.append(total)
            total += len(group)
        self._counts = [len(group) for group in cue_words]

    def time_of(self, word: int) -> float:
        cue = bisect.bisect_right(self._first_word, word) - 1
        start = self._cues[cue].ts
        if cue + 1 >= len(self._cues) or not self._counts[cue]:
            return start
        share = (word - self._first_word[cue]) / self._counts[cue]
        return start + share * (self._cues[cue + 1].ts - start)


def _supplies(cues, offsets: list[float], duration: float) -> bool:
    """D5: the offset is small, the cues reach both ends, and no gap could hide speech."""
    if max(abs(offset) for offset in offsets) > SUPPLY_OFFSET:
        return False
    if cues[0].ts > END_TOLERANCE or abs(duration - cues[-1].ts) > END_TOLERANCE:
        return False
    gaps = (later.ts - earlier.ts for earlier, later in zip(cues, cues[1:], strict=False))
    return max(gaps, default=0.0) <= GAP_BOUND
