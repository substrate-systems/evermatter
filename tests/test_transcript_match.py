"""Whether a transcript belongs to a recording: the scoring rules and the sampler.

Text here is invented. The constants of the method were set on real recordings; these
cases pin what a later change could break, and size themselves from the constants.
"""

from __future__ import annotations

import struct
import wave
from pathlib import Path

import pytest

from evermatter import semantic_segments, transcript_match
from evermatter.transcript_match import Match, Sample, match_transcript

# A harbour programme, one cue every ten seconds.
HARBOUR = [
    "Welcome back to the harbour notes, where we follow the small boats of Quillhaven through the long grey winter.",
    "Today the ferry master explains why she paints every lantern a different shade of green before the tide turns.",
    "The first lantern guides the fish carts along the northern quay and the second warns the barges about the shallow bar.",
    "Nobody in the village remembers who taught the children to count the gulls at dawn but the tally is kept anyway.",
    "A retired cartographer named Odalys Venn rents the loft above the net store and draws the coastline from memory each evening.",
    "Her maps disagree with the official charts in three places, and in each place the fishermen quietly side with her.",
    "She says the sandbank west of the pier moves a full boat length every spring, which no survey has ever recorded.",
    "The baker delivers warm rye loaves to the lighthouse in a basket tied to a rope, and the keeper sends back jars of plum jam.",
    "During the storm of last November the rope snapped, and a loaf of bread floated out past the breakwater like a tiny raft.",
    "The harbour council voted to replace the rope with a pulley, but the keeper refused because the old rope has a story attached.",
    "Visitors are welcome on the first Sunday of the month, when the lamp is lit at noon so everyone can watch the lens turn.",
    "Thank you for listening, and remember to check the tide table before you walk out to the old stone beacon.",
]

# Another programme that opens with the same three cues, then goes elsewhere.
SALT_WORKS = HARBOUR[:3] + [
    "Across the estuary the salt works still rake their shallow pans by hand, one pan for each family on the flats.",
    "The rakers say the crystals grow finest on windless afternoons, when the brine turns the colour of pale amber.",
    "Last summer an inspector arrived with a clipboard and counted forty pans where the register listed only thirty.",
    "The extra ten belong to a widow who inherited them from her uncle and never thought to write them down.",
    "She now sells her salt in small linen bags, each stitched with a thread the colour of the evening sky.",
    "A travelling chef bought every bag in the first week and asked whether the pans could be rented for a feast.",
    "The families met in the old drying shed and agreed, after a long argument about the price of firewood.",
    "Nobody has regretted it, though the feast ran late and the tide came in before the last guest had left.",
]

CUE_SECONDS = 10.0
FIRST_AT, SECOND_AT = (
    4,
    8,
)  # the cue each sample opens on; three cues, about thirty seconds of speech


def timed(cues: list[str], *, shift: float = 0.0) -> str:
    return semantic_segments.render_timed_lines(
        [(at * CUE_SECONDS + shift, 0.0, text, None) for at, text in enumerate(cues)]
    )


def sample_of(cues: list[str], at: int) -> Sample:
    return Sample.of(at * CUE_SECONDS, " ".join(cues[at : at + 3]))


def pair_of(
    cues: list[str], first_at: int = FIRST_AT, second_at: int = SECOND_AT
) -> tuple[Sample, Sample]:
    return sample_of(cues, first_at), sample_of(cues, second_at)


def duration_of(cues: list[str]) -> float:
    return (len(cues) - 1) * CUE_SECONDS + 2


def test_the_right_pair_matches_and_supplies_its_text() -> None:
    first, second = pair_of(HARBOUR)

    verdict = match_transcript(first, second, timed(HARBOUR), duration_of(HARBOUR))

    assert verdict.matches
    assert verdict.supplies
    assert abs(verdict.offset) < 1.0


def test_a_shared_introduction_does_not_match() -> None:
    first, second = pair_of(
        HARBOUR, 0, SECOND_AT
    )  # the first sample lies in the opening both programmes share

    own = match_transcript(first, second, timed(HARBOUR), duration_of(HARBOUR))
    other = match_transcript(first, second, timed(SALT_WORKS), duration_of(SALT_WORKS))

    assert own.matches
    assert other == Match(False, None, False)


def test_samples_that_arrive_in_the_wrong_order_do_not_match() -> None:
    first, second = pair_of(HARBOUR)

    verdict = match_transcript(second, first, timed(HARBOUR), duration_of(HARBOUR))

    assert not verdict.matches


def test_two_stretches_at_different_offsets_do_not_match() -> None:
    first, second = pair_of(HARBOUR)
    drifting = HARBOUR[:SECOND_AT]
    late = timed(
        HARBOUR[SECOND_AT:], shift=SECOND_AT * CUE_SECONDS + 4 * transcript_match.OFFSET_AGREEMENT
    )
    transcript = timed(drifting) + "\n" + late

    verdict = match_transcript(first, second, transcript, duration_of(HARBOUR))

    assert not verdict.matches


def test_a_steady_offset_links_but_does_not_supply() -> None:
    first, second = pair_of(HARBOUR)
    offset = 2 * transcript_match.SUPPLY_OFFSET

    verdict = match_transcript(first, second, timed(HARBOUR, shift=offset), duration_of(HARBOUR))

    assert verdict.matches
    assert verdict.offset == pytest.approx(offset, abs=1.0)
    assert not verdict.supplies


def test_a_gap_between_cues_stops_supply_but_not_the_link() -> None:
    first, second = pair_of(HARBOUR)
    gap = transcript_match.GAP_BOUND + CUE_SECONDS
    cues = HARBOUR[:-1]
    transcript = timed(cues) + "\n" + timed(HARBOUR[-1:], shift=(len(cues) - 1) * CUE_SECONDS + gap)
    duration = (len(cues) - 1) * CUE_SECONDS + gap + 2

    verdict = match_transcript(first, second, transcript, duration)

    assert verdict.matches
    assert not verdict.supplies


def test_a_transcript_that_stops_short_of_the_recording_does_not_supply() -> None:
    first, second = pair_of(HARBOUR)

    verdict = match_transcript(
        first, second, timed(HARBOUR), duration_of(HARBOUR) + 4 * transcript_match.END_TOLERANCE
    )

    assert verdict.matches
    assert not verdict.supplies


def test_an_untimed_transcript_links_without_an_offset_or_supply() -> None:
    first, second = pair_of(HARBOUR)

    verdict = match_transcript(first, second, " ".join(HARBOUR), duration_of(HARBOUR))

    assert verdict == Match(True, None, False)


def test_a_sample_with_too_few_words_fits_nothing() -> None:
    words = " ".join(HARBOUR[FIRST_AT].split()[: transcript_match.MIN_WORDS - 1])
    first, second = Sample.of(FIRST_AT * CUE_SECONDS, words), sample_of(HARBOUR, SECOND_AT)

    verdict = match_transcript(first, second, " ".join(HARBOUR), duration_of(HARBOUR))

    assert not verdict.matches


def test_a_looping_sample_does_not_fit_a_transcript_that_says_the_phrase_once() -> None:
    looping = Sample.of(
        2 * CUE_SECONDS, " ".join([HARBOUR[3]] * 8)
    )  # an engine stuck on one sentence
    second = sample_of(HARBOUR, SECOND_AT)

    verdict = match_transcript(looping, second, " ".join(HARBOUR), duration_of(HARBOUR))

    assert not verdict.matches


# The same programme in a script without spaces between words, with subtitle breaks that
# fall inside its sentences.
MARKET = [
    "欢迎收听今天的港口笔记，我们一起走进清晨的鱼市，看看渔民如何整理一夜的收获。",
    "负责称重的老人说，秤杆是他祖父亲手刻的，每一道刻痕都对应着一种鱼的价钱。",
    "市场东边有一家卖热豆浆的小摊，摊主每天凌晨三点起床，把磨好的豆浆煮到冒泡。",
    "潮水退去以后，孩子们会沿着石阶捡拾贝壳，再把最漂亮的几枚交给灯塔的看守人。",
    "看守人把贝壳排在窗台上，据说从排列的顺序可以猜出明天是晴天还是下雨。",
    "去年冬天的一场大雪压坏了码头的棚顶，村里人用一个下午就把木梁重新架了起来。",
    "修理的时候，一位远道而来的画家一直坐在旁边，把每个人的动作都画进了速写本。",
    "那本速写本后来被送给了学校，如今挂在教室的墙上，学生们叫它渔村的日记。",
    "每年春天，渔船出海之前都要在码头上摆一张长桌，所有人一起吃一顿简单的早饭。",
    "桌上有咸菜、白粥和煎得金黄的小鱼，没有人说话，只听得见远处海鸥的叫声。",
    "吃完早饭，最年长的船长会把一盏旧油灯点亮，送到第一艘出发的小船上。",
    "感谢你的收听，记得出门之前看一看潮汐表，我们下期节目再见。",
]


def test_a_script_without_spaces_matches_across_different_line_breaks() -> None:
    first, second = pair_of(MARKET)
    rebroken = [line[: len(line) // 3] + "\n" + line[len(line) // 3 :] for line in MARKET]
    transcript = semantic_segments.render_timed_lines(
        [
            (at * CUE_SECONDS + half * CUE_SECONDS / 2, 0.0, piece, None)
            for at, line in enumerate(rebroken)
            for half, piece in enumerate(line.split("\n"))
        ]
    )

    verdict = match_transcript(first, second, transcript, duration_of(MARKET))

    assert verdict.matches
    assert not match_transcript(first, second, timed(HARBOUR), duration_of(HARBOUR)).matches


# --- Sampling -------------------------------------------------------------------------


class _Segment:
    def __init__(self, start: float, end: float, text: str) -> None:
        self.start, self.end, self.text = start, end, text


class _RecordingEngine:
    """Keeps what each window held, as the engine would have received it."""

    def __init__(self) -> None:
        self.windows: list[tuple[float, float, float]] = []

    def transcribe(self, path: Path, **_options):
        data = path.read_bytes()
        audio = struct.unpack(f"<{(len(data) - 44) // 4}f", data[44:])
        self.windows.append((len(audio) / transcript_match._sample_rate(), audio[0], audio[-1]))
        return iter([_Segment(0.5, 20.0, f"words of window {len(self.windows)}")]), "test-engine"


def _write_steps(path: Path, seconds: int, rate: int = 16000) -> None:
    """A mono file whose level rises by one step every ten seconds."""
    levels = bytearray()
    for step in range(seconds // 10):
        levels += struct.pack("<h", int(2500 * (step + 1))) * (10 * rate)
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(bytes(levels))


@pytest.mark.frame_codecs
def test_samples_come_from_a_third_and_two_thirds_of_the_recording(tmp_path: Path) -> None:
    pytest.importorskip("av")
    recording = tmp_path / "steps.wav"
    _write_steps(recording, 120)
    engine = _RecordingEngine()

    samples = transcript_match.sample_recording(recording, transcriber=engine)

    assert samples is not None
    assert samples.duration == pytest.approx(120.0)
    assert samples.first.start == pytest.approx(40.5, abs=0.1)
    assert samples.second.start == pytest.approx(80.5, abs=0.1)
    step = 2500 / 32768
    first_window, second_window = engine.windows
    assert first_window[0] == pytest.approx(transcript_match.SAMPLE_SECONDS, abs=0.1)
    assert first_window[1] == pytest.approx(
        5 * step, abs=0.01
    )  # the fifth step starts at forty seconds
    assert second_window[1] == pytest.approx(9 * step, abs=0.01)


@pytest.mark.frame_codecs
def test_a_recording_too_short_for_two_windows_or_unreadable_has_no_samples(tmp_path: Path) -> None:
    pytest.importorskip("av")
    short = tmp_path / "short.wav"
    _write_steps(short, 60)
    garbage = tmp_path / "garbage.wav"
    garbage.write_bytes(b"this is not audio" * 100)
    engine = _RecordingEngine()

    assert transcript_match.sample_recording(short, transcriber=engine) is None
    assert transcript_match.sample_recording(garbage, transcriber=engine) is None
    assert engine.windows == []


@pytest.mark.frame_codecs
def test_a_failing_engine_ends_the_comparison_but_a_busy_one_returns_the_job(
    tmp_path: Path,
) -> None:
    pytest.importorskip("av")
    from evermatter import asr_runtime

    recording = tmp_path / "steps.wav"
    _write_steps(recording, 120)

    class Failing:
        def transcribe(self, path: Path, **_options):
            raise asr_runtime.ASRComputeRuntimeError("the engine's runtime failed")

    class Busy:
        def transcribe(self, path: Path, **_options):
            raise asr_runtime.ASRGpuBusy("another process holds the GPU")

    assert transcript_match.sample_recording(recording, transcriber=Failing()) is None
    with pytest.raises(asr_runtime.ASRGpuBusy):
        transcript_match.sample_recording(recording, transcriber=Busy())
