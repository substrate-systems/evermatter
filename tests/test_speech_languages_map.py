"""Tests for the language map stand-in (`language_map.py`): units, the main language, admission and boundaries.

The instruments are stubs that read a clip's language from its sample values; no model loads.
"""

import sys
from pathlib import Path

import numpy as np
import pytest

HARNESS = Path(__file__).resolve().parents[1] / "benchmarks" / "speech_languages"
sys.path.insert(0, str(HARNESS))

import language_map as lm  # noqa: E402

RATE = lm.SAMPLE_RATE
FIXED = lm.Fixed(naming_clip_seconds=30, boundary_shift_seconds=1.0, quiet_frame_seconds=0.02,
                 quiet_radius_seconds=0.5, top=5)
SAME_SPOKEN = lm.load_same_spoken(HARNESS / "same-spoken.json")


def s(seconds: float) -> int:
    return int(round(seconds * RATE))


def setting(name="s", unit_max=6, floor=0.2):
    return lm.Setting(name, unit_min_seconds=3, unit_max_seconds=unit_max, run_min_seconds=3, main_floor=floor)


class Stub:
    """Reads a clip as the mean of the distributions its sample values stand for; other values read as nothing."""

    def __init__(self, levels: dict[float, dict[str, float]]):
        self.levels = levels
        self.calls = 0

    def read(self, audio):
        self.calls += 1
        acc, count = {}, 0
        for level, dist in self.levels.items():
            n = int(np.sum(np.isclose(audio, level, atol=1e-4)))
            count += n
            for code, p in dist.items():
                acc[code] = acc.get(code, 0.0) + p * n
        return [(code, value / count) for code, value in acc.items()]


EN, HI, MARATHI_LIKE = 0.1, 0.3, 0.5
WHISPER = {EN: {"en": 1.0, "hi": 0.0}, HI: {"hi": 1.0, "en": 0.0}, MARATHI_LIKE: {"mr": 0.6, "hi": 0.4}}


def audio_of(*stretches, length=None):
    """Audio from (start s, end s, level) stretches; the rest is silence."""
    end = max(stop for _, stop, _ in stretches) if length is None else length
    audio = np.zeros(s(end), dtype=np.float32)
    for start, stop, level in stretches:
        audio[s(start):s(stop)] = level
    return audio


def test_units_merge_short_pieces_and_split_long_ones_by_speech_time():
    merged = lm.build_units([(0, s(1)), (s(1.5), s(2.5)), (s(3), s(5)), (s(6), s(7))], s(3), s(6))
    split = lm.build_units([(0, s(2)), (s(3), s(10))], s(3), s(6))

    # 1 + 1 + 2 s reach three seconds; the last second is too short alone and joins that unit.
    assert merged == [((0, s(1)), (s(1.5), s(2.5)), (s(3), s(5)), (s(6), s(7)))]
    # Nine seconds of speech over six split into two units of 4.5 s, the cut inside the second piece.
    assert split == [((0, s(2)), (s(3), s(5.5))), ((s(5.5), s(10)),)]


def test_main_language_is_the_label_with_most_speech_time_not_most_units():
    # One 10 s Hindi unit, then three 3 s English units after a pause.
    audio = audio_of((0, 10, HI), (11, 14, EN), (14.5, 17.5, EN), (18, 21, EN))
    pieces = [(0, s(10)), (s(11), s(14)), (s(14.5), s(17.5)), (s(18), s(21))]

    maps, _ = lm.map_case("W", [setting(unit_max=10)], FIXED, audio, pieces, {"whisper": Stub(WHISPER)},
                          same_spoken=SAME_SPOKEN)
    result = maps["s"]

    assert result["main_language"] == "hi"
    assert [(run["language"], run["admitted"]) for run in result["runs"]] == [("en", True)]
    assert result["timeline"] == [{"start": 0.0, "end": 10.5, "language": "hi"},
                                  {"start": 10.5, "end": 21.0, "language": "en"}]


def test_main_floor_decides_a_close_pair_and_settings_share_the_screen():
    # Hindi, then 6 s that Whisper hears as Marathi at 0.6 and Hindi at 0.4, then Hindi; pauses between.
    audio = audio_of((0, 6, HI), (7, 13, MARATHI_LIKE), (14, 20, HI))
    pieces = [(0, s(6)), (s(7), s(13)), (s(14), s(20))]
    screen = Stub(WHISPER)

    maps, shared = lm.map_case("W", [setting("loose", floor=0.5), setting("strict", floor=0.2)], FIXED, audio,
                               pieces, {"whisper": screen}, same_spoken=SAME_SPOKEN)

    assert maps["loose"]["languages"] == ["hi", "mr"]
    assert maps["strict"]["languages"] == ["hi"]
    assert maps["strict"]["runs"][0]["main_probability"] == 0.4
    assert screen.calls == shared["readings"] == 3
    assert maps["loose"]["passes"] == maps["strict"]["passes"] == {"screen": 3, "naming": 0, "boundary": 0}


def test_a_switch_without_a_pause_is_placed_by_shifted_clips_and_moved_to_the_quietest_point():
    # One 12 s piece: English to 7 s, then Hindi, with a near-silent 20 ms at 7.10 s. Units split it at 6 s.
    audio = audio_of((0, 7, EN), (7, 12, HI), (7.10, 7.12, 0.001))
    screen = Stub({**WHISPER, 0.001: {}})

    result = lm.map_case("W", [setting()], FIXED, audio, [(0, s(12))], {"whisper": screen},
                         same_spoken=SAME_SPOKEN)[0]["s"]

    boundary = result["boundaries"][0]
    assert (boundary["join"], boundary["placed"], boundary["at"]) == (6.0, 7.0, 7.11)
    assert [clip["label"] for clip in boundary["clips"]] == ["en", "en", "en", "hi"]
    assert result["timeline"] == [{"start": 0.0, "end": 7.11, "language": "en"},
                                  {"start": 7.11, "end": 12.0, "language": "hi"}]
    assert result["passes"]["boundary"] == 4


def test_ew_names_the_main_language_and_admits_runs_with_whisper_not_with_the_screen_label():
    # ECAPA hears the main speech as "ur" and the run as "en"; Whisper hears them as Hindi and English.
    audio = audio_of((0, 6, HI), (7, 13, EN), (14, 20, HI))
    pieces = [(0, s(6)), (s(7), s(13)), (s(14), s(20))]
    ecapa = Stub({HI: {"ur": 0.9, "hi": 0.1}, EN: {"en": 1.0}})
    whisper = Stub(WHISPER)

    result = lm.map_case("EW", [setting()], FIXED, audio, pieces, {"ecapa": ecapa, "whisper": whisper},
                         same_spoken=SAME_SPOKEN)[0]["s"]

    assert (result["main_label"], result["main_language"]) == ("ur", "hi")
    assert result["languages"] == ["en", "hi"]
    assert result["passes"] == {"screen": 3, "naming": 2, "boundary": 0}
    assert result["main_naming"]["clip"] == [[0.0, 6.0], [14.0, 20.0]]


def test_ew_admits_a_run_only_when_whisper_agrees_with_the_screen_label():
    # English, then 6 s ECAPA hears as Romanian and Whisper as French, English, then 6 s of Hindi that ECAPA
    # hears as Urdu and Whisper as Hindi, then English; pauses between.
    OTHER = 0.7
    audio = audio_of((0, 6, EN), (7, 13, OTHER), (14, 20, EN), (21, 27, HI), (28, 34, EN))
    pieces = [(0, s(6)), (s(7), s(13)), (s(14), s(20)), (s(21), s(27)), (s(28), s(34))]
    ecapa = Stub({EN: {"en": 1.0}, OTHER: {"ro": 1.0}, HI: {"ur": 0.9, "hi": 0.1}})
    whisper = Stub({EN: {"en": 1.0}, OTHER: {"fr": 1.0}, HI: {"hi": 1.0}})

    result = lm.map_case("EW", [setting()], FIXED, audio, pieces, {"ecapa": ecapa, "whisper": whisper},
                         same_spoken=SAME_SPOKEN)[0]["s"]

    # The French run has no French screen label, so it stays English; Urdu and Hindi are one spoken language,
    # so the Urdu label agrees with Whisper's Hindi.
    assert [(run["labels"], run["screen_agrees"], run["language"]) for run in result["runs"]] == [
        (["ro"], False, "en"), (["ur"], True, "hi")]
    assert result["languages"] == ["en", "hi"]


@pytest.mark.parametrize("kind", ["W", "EW", "E"])
def test_a_run_heard_in_the_main_languages_same_spoken_group_keeps_the_main_language(kind):
    # Hindi, then 6 s every instrument hears as Urdu, then Hindi; pauses between.
    URDU = 0.9
    audio = audio_of((0, 6, HI), (7, 13, URDU), (14, 20, HI))
    pieces = [(0, s(6)), (s(7), s(13)), (s(14), s(20))]
    heard = {HI: {"hi": 1.0}, URDU: {"ur": 0.95, "hi": 0.05}}
    instruments = {"whisper": Stub(heard), "ecapa": Stub(heard)}

    result = lm.map_case(kind, [setting()], FIXED, audio, pieces, instruments, same_spoken=SAME_SPOKEN)[0]["s"]

    assert result["main_language"] == "hi"
    assert result["main_spoken_group"]["languages"] == ["hi", "ur"]
    assert [(run["labels"], run["same_spoken_as_main"], run["admitted"]) for run in result["runs"]] == [
        (["ur"], True, False)]
    assert result["languages"] == ["hi"]


def test_a_same_spoken_main_language_is_named_from_the_clip_and_the_groups_runs_not_the_clip_alone():
    # An Urdu recording: ECAPA labels 12 s "hi" (the main label) and three 6 s runs "ur". Whisper reads the main
    # label's clip as Hindi 0.6, but each run as Urdu 0.9. One clip would name the recording Hindi.
    URDU = 0.9
    audio = audio_of((0, 6, HI), (7, 13, URDU), (14, 20, HI), (21, 27, URDU), (28, 34, HI), (35, 41, URDU))
    pieces = [(0, s(6)), (s(7), s(13)), (s(14), s(20)), (s(21), s(27)), (s(28), s(34)), (s(35), s(41))]
    ecapa = Stub({HI: {"hi": 1.0}, URDU: {"ur": 1.0}})
    whisper = Stub({HI: {"hi": 0.6, "ur": 0.4}, URDU: {"ur": 0.9, "hi": 0.1}})

    result = lm.map_case("EW", [setting()], FIXED, audio, pieces, {"ecapa": ecapa, "whisper": whisper},
                         same_spoken=SAME_SPOKEN)[0]["s"]

    assert result["main_naming"]["clip_top"][0][0] == "hi"
    assert result["main_language"] == "ur"
    assert [run["admitted"] for run in result["runs"]] == [False, False, False]
    assert result["languages"] == ["ur"]


def test_the_heard_floor_keeps_a_close_relative_heard_with_middling_confidence_in_the_main_language():
    # Azerbaijani, then 6 s both instruments hear as Turkish (Whisper only 0.7), Azerbaijani, then 6 s of English
    # heard at 0.95, then Azerbaijani. With a heard floor of 0.8 only the English run joins the map.
    AZ, TR_LIKE = 0.2, 0.4
    audio = audio_of((0, 6, AZ), (7, 13, TR_LIKE), (14, 20, AZ), (21, 27, EN), (28, 34, AZ))
    pieces = [(0, s(6)), (s(7), s(13)), (s(14), s(20)), (s(21), s(27)), (s(28), s(34))]
    ecapa = Stub({AZ: {"az": 1.0}, TR_LIKE: {"tr": 1.0}, EN: {"en": 1.0}})
    whisper = Stub({AZ: {"az": 1.0}, TR_LIKE: {"tr": 0.7, "az": 0.15, "en": 0.15},
                    EN: {"en": 0.95, "az": 0.05}})
    floored = lm.Setting("floored", unit_min_seconds=3, unit_max_seconds=6, run_min_seconds=3, main_floor=0.2,
                         heard_floor=0.8)

    results = lm.map_case("EW", [setting(), floored], FIXED, audio, pieces, {"ecapa": ecapa, "whisper": whisper},
                          same_spoken=SAME_SPOKEN)[0]

    assert results["s"]["languages"] == ["az", "en", "tr"]
    assert [run["admitted"] for run in results["floored"]["runs"]] == [False, True]
    assert results["floored"]["languages"] == ["az", "en"]
