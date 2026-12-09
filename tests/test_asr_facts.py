"""Per-window language facts: shares, spans, flags, the pin and the job payload.

The engines tag each segment with the language its window decoded in; these tests
cover the derivation that turns the tags into the sidecar's `asr_*` fields — over
arbitrary codes, never a list of languages.
"""

import pytest

from evermatter import preserve
from evermatter.asr_facts import (
    AsrFacts,
    check_settings,
    derive_language_facts,
    language_flags,
    language_spans,
    other_languages_heard,
    vad_groups,
)


class _Seg:
    """A segment as the engines tag it; None says the tag was never set."""

    def __init__(
        self,
        start,
        end,
        *,
        language=None,
        detected_language=None,
        language_probability=None,
        compression_ratio=None,
        window=None,
        window_slices=None,
        window_redecoded=None,
        window_loops=None,
        text=None,
        text_dropped=None,
    ):
        self.start = start
        self.end = end
        self.language = language
        self.detected_language = detected_language
        self.language_probability = language_probability
        self.compression_ratio = compression_ratio
        self.window = window
        self.window_slices = window_slices
        self.window_redecoded = window_redecoded
        self.window_loops = window_loops
        if text is not None:
            self.text = text
        if text_dropped is not None:
            self.text_dropped = text_dropped


def _report(**thresholds):
    return AsrFacts(thresholds=thresholds or None)


def test_vad_groups_merge_short_chunks_and_keep_a_short_last_group_with_its_neighbour() -> None:
    intervals = [(0.0, 0.7), (0.7, 1.5), (1.5, 3.5), (3.5, 3.9)]

    assert vad_groups(intervals, 1.5) == [
        [(0.0, 0.7), (0.7, 1.5)],
        [(1.5, 3.5), (3.5, 3.9)],
    ]
    assert vad_groups([(0.0, 0.4), (0.4, 0.8)], 1.5) == [[(0.0, 0.4), (0.4, 0.8)]]


def test_shares_follow_decoded_seconds_and_the_dominant_language_leads() -> None:
    report = _report()
    segments = [
        _Seg(0.0, 20.0, language="aa"),
        _Seg(20.0, 30.0, language="bb", language_probability=0.5),
        _Seg(30.0, 40.0, language="bb", language_probability=0.7),
    ]

    derive_language_facts(report, segments)

    assert report.languages == {"aa": 0.5, "bb": 0.5}
    assert report.language == "aa"  # first on a tie: the earlier passage wins
    assert report.language_probability is None  # the dominant code was never measured


def test_the_dominant_probability_is_the_weighted_mean_of_its_segments() -> None:
    report = _report()
    segments = [
        _Seg(0.0, 10.0, language="aa", language_probability=0.5),
        _Seg(10.0, 30.0, language="aa", language_probability=0.8),
        _Seg(30.0, 40.0, language="bb", language_probability=0.9),
    ]

    derive_language_facts(report, segments)

    assert report.language == "aa" and report.languages == {"aa": 0.75, "bb": 0.25}
    assert report.language_probability == pytest.approx((0.5 * 10 + 0.8 * 20) / 30)


def test_untagged_segments_fall_back_to_the_file_level_detection() -> None:
    report = _report()
    report.language = "cc"
    report.language_probability = 0.42
    segments = [_Seg(0.0, 5.0), _Seg(5.0, 10.0)]

    derive_language_facts(report, segments)

    # One file-level detection counts for every segment it decoded.
    assert report.languages == {"cc": 1.0}
    assert report.language_probability == pytest.approx(0.42)


def test_a_recording_with_no_decoded_speech_records_no_language() -> None:
    report = _report()
    report.language = "cc"  # the engine's file-level guess still does not count

    derive_language_facts(report, [])

    assert report.language is None and report.languages is None
    assert report.language_probability is None and report.language_spans is None
    assert report.flags == []


def test_a_requested_decodes_segments_without_a_measured_probability() -> None:
    report = _report()
    report.language = "dd"  # forced; the engine measured nothing
    segments = [_Seg(0.0, 5.0, language="dd")]

    derive_language_facts(report, segments)

    assert report.languages == {"dd": 1.0} and report.language_probability is None


def test_spans_merge_runs_cut_at_the_limit_and_say_so() -> None:
    entries = [
        (0.0, 5.0, "aa"),
        (5.0, 10.0, "aa"),  # same language: one span
        (10.0, 12.0, "bb"),
        (12.0, 14.0, "cc"),
        (14.0, 15.0, "cc"),
        (15.0, 20.0, "aa"),
    ]

    spans, truncated = language_spans(entries, limit=3)

    assert truncated is True
    assert spans == [
        {"language": "aa", "start": 0.0, "end": 10.0},
        {"language": "bb", "start": 10.0, "end": 12.0},
        {"language": "cc", "start": 12.0, "end": 15.0},
    ]
    assert language_spans(entries)[1] is False


def test_a_short_span_merges_into_its_neighbour_and_can_reunite_a_run() -> None:
    entries = [(0.0, 10.0, "aa"), (10.0, 10.5, "bb"), (10.5, 20.0, "aa")]

    spans, _truncated = language_spans(entries, min_seconds=1.0)

    # The half-second middle is absorbed; the two "aa" runs become one span.
    assert spans == [{"language": "aa", "start": 0.0, "end": 20.0}]


def test_flags_mark_repetition_uncertain_and_mixed_windows_in_time_order() -> None:
    policy = {
        "compression_ratio_threshold": 2.4,
        "language_threshold": 0.5,
        "slice_probability": 0.9,
        "flag_limit": 60,
    }
    segments = [
        _Seg(0.0, 10.0, language="aa", compression_ratio=3.5, window=0, language_probability=0.9),
        _Seg(10.0, 20.0, language="aa", compression_ratio=1.0, window=1, language_probability=0.3),
        _Seg(
            20.0,
            30.0,
            language="bb",
            compression_ratio=1.0,
            window=2,
            language_probability=0.9,
            window_slices=[("bb", 0.95), ("aa", 0.92)],
        ),
    ]
    entries = [(s.start, s.end, s.language) for s in segments]

    flags, truncated = language_flags(segments, entries, policy)

    assert flags == [
        {"reason": "repetition", "start": 0.0, "end": 10.0},
        {"reason": "language_uncertain", "start": 10.0, "end": 20.0},
        {"reason": "language_mixed", "start": 20.0, "end": 30.0},
    ]
    assert truncated is False


def test_flags_stop_at_the_policy_bound_and_say_so() -> None:
    policy = {"compression_ratio_threshold": 2.4, "flag_limit": 2}
    segments = [_Seg(float(i), float(i) + 1.0, language="aa", compression_ratio=9.9) for i in range(4)]
    entries = [(s.start, s.end, s.language) for s in segments]

    flags, truncated = language_flags(segments, entries, policy)

    assert len(flags) == 2 and truncated is True


def test_a_window_the_switch_rule_held_back_is_flagged_uncertain() -> None:
    policy = {"language_threshold": 0.5, "flag_limit": 60}
    segments = [
        _Seg(0.0, 10.0, language="aa", detected_language="aa", language_probability=0.97, window=0),
        # The switch rule overrode this window's confident-but-different top detection:
        # the flag carries the window's extent even though the detection measured high.
        _Seg(10.0, 14.0, language="aa", detected_language="bb", language_probability=0.8, window=1),
        _Seg(14.0, 20.0, language="aa", detected_language="bb", language_probability=0.8, window=1),
        _Seg(20.0, 30.0, language="bb", detected_language="bb", language_probability=0.95, window=2),
    ]
    entries = [(s.start, s.end, s.language) for s in segments]

    flags, truncated = language_flags(segments, entries, policy)

    assert flags == [{"reason": "language_uncertain", "start": 10.0, "end": 20.0}]
    assert truncated is False


def test_a_window_decoded_again_after_a_repeating_hold_stays_flagged_uncertain() -> None:
    """The held decode repeated; the window's second decode ran in its own top-1 language,

    so detected and decoded codes match again — the window stays doubtful anyway.
    """
    policy = {"language_threshold": 0.5, "flag_limit": 60}
    segments = [
        _Seg(0.0, 10.0, language="aa", detected_language="aa", language_probability=0.97, window=0),
        _Seg(10.0, 20.0, language="bb", detected_language="bb", language_probability=0.6, window=1, window_redecoded=True),
        _Seg(20.0, 30.0, language="bb", detected_language="bb", language_probability=0.95, window=2),
    ]
    entries = [(s.start, s.end, s.language) for s in segments]

    flags, truncated = language_flags(segments, entries, policy)

    assert flags == [{"reason": "language_uncertain", "start": 10.0, "end": 20.0}]
    assert truncated is False


def test_a_window_matching_its_detection_is_not_flagged_without_the_threshold() -> None:
    segments = [_Seg(0.0, 10.0, language="aa", detected_language="aa", language_probability=0.9, window=0)]
    entries = [(s.start, s.end, s.language) for s in segments]

    flags, _truncated = language_flags(segments, entries, {})

    assert flags == []


def test_flags_skip_unmeasured_windows_and_low_confidence_slice_codes() -> None:
    policy = {"language_threshold": 0.5, "slice_probability": 0.9}
    segments = [
        _Seg(0.0, 10.0, language="aa", window=0),  # no measurement at all
        _Seg(
            10.0,
            20.0,
            language="aa",
            window=1,
            language_probability=0.9,
            window_slices=[("aa", 0.95), ("bb", 0.4)],  # a faint second code does not mix
        ),
    ]
    entries = [(s.start, s.end, s.language) for s in segments]

    flags, truncated = language_flags(segments, entries, policy)

    assert flags == [] and truncated is False


def test_from_payload_ignores_fields_a_newer_writer_added() -> None:
    facts = AsrFacts.from_payload(
        {"language": "aa", "language_probability": 0.5, "future_field": {"any": "thing"}, "another": [1, 2]}
    )

    assert (facts.language, facts.language_probability) == ("aa", 0.5)


def test_from_payload_still_refuses_corrupt_known_fields() -> None:
    with pytest.raises(ValueError):
        AsrFacts.from_payload({"language_probability": "high"})
    with pytest.raises(ValueError):
        AsrFacts.from_payload({"languages": ["aa"]})
    with pytest.raises(ValueError):
        AsrFacts.from_payload({"language_mode": "both"})
    with pytest.raises(ValueError):
        AsrFacts.from_payload("not a mapping")



def test_a_blank_text_segment_counts_no_language_seconds_spans_or_repetition() -> None:
    report = _report(compression_ratio_threshold=2.4)
    segments = [
        _Seg(0.0, 5.0, language="aa", compression_ratio=9.9, text="   "),
        _Seg(5.0, 10.0, language="aa", compression_ratio=1.0, text="words"),
    ]

    derive_language_facts(report, segments)

    assert report.language_seconds == {"aa": 5.0}
    assert report.language_spans == [{"language": "aa", "start": 5.0, "end": 10.0}]
    assert report.flags == []


def test_a_window_that_loops_over_short_segments_is_flagged_once_over_its_span() -> None:
    """One line repeated over short segments loops by the decoder's joined-text rule while no segment does."""
    policy = {"compression_ratio_threshold": 2.4, "flag_limit": 60}
    looping = [
        _Seg(10.0 + i, 11.0 + i, language="aa", language_probability=0.9, compression_ratio=0.6, window=1, window_loops=True)
        for i in range(10)
    ]
    segments = [_Seg(0.0, 10.0, language="aa", language_probability=0.9, compression_ratio=1.2, window=0), *looping]
    entries = [(s.start, s.end, s.language) for s in segments]

    flags, _truncated = language_flags(segments, entries, policy)

    assert flags == [{"reason": "repetition", "start": 10.0, "end": 20.0}]


def test_a_looping_window_with_a_flagged_segment_gets_no_second_repetition_flag() -> None:
    policy = {"compression_ratio_threshold": 2.4, "flag_limit": 60}
    segments = [
        _Seg(0.0, 5.0, language="aa", language_probability=0.9, compression_ratio=3.1, window=0, window_loops=True),
        _Seg(5.0, 9.0, language="aa", language_probability=0.9, compression_ratio=1.0, window=0, window_loops=True),
    ]
    entries = [(s.start, s.end, s.language) for s in segments]

    flags, _truncated = language_flags(segments, entries, policy)

    assert flags == [{"reason": "repetition", "start": 0.0, "end": 5.0}]


def test_a_dropped_tail_region_is_flagged_as_dropped_text_and_counts_no_language_seconds() -> None:
    report = _report()
    segments = [_Seg(5.0, 30.0, language="aa", language_probability=0.9, window=0, text="", text_dropped=True)]

    derive_language_facts(report, segments)

    assert report.language is None and report.language_seconds is None and report.language_spans is None
    assert report.flags == [{"reason": "text_dropped", "start": 5.0, "end": 30.0}]


def test_the_hold_floor_lets_a_weak_change_count_in_other_languages_heard() -> None:
    windows = [
        {"language": "de", "probability": 0.95, "probabilities": {"de": 0.95, "en": 0.05}, "speech_seconds": 30.0},
        {"language": "en", "probability": 0.6, "probabilities": {"en": 0.6, "de": 0.01}, "speech_seconds": 30.0},
        {"language": "de", "probability": 0.95, "probabilities": {"de": 0.95, "en": 0.05}, "speech_seconds": 30.0},
    ]

    heard = other_languages_heard(windows, "de", 0.9, hold_min=0.05)

    assert heard == {"en": 30.0}


def test_the_language_check_basis_carries_the_hold_and_last_window_settings() -> None:
    settings = check_settings(
        {
            "check_min_seconds": 5.0,
            "switch_probability": 0.9,
            "hold_min_probability": 0.05,
            "hold_min_top_probability": 0.5,
            "last_window_probability": 0.75,
            "tail_switch_probability": 0.5,
        }
    )

    assert settings == {
        "check_min_seconds": 5.0,
        "switch_probability": 0.9,
        "hold_min_probability": 0.05,
        "hold_min_top_probability": 0.5,
        "last_window_probability": 0.75,
    }


def test_the_hold_floor_does_not_let_a_weak_top_language_take_a_window() -> None:
    # A language the model reads badly scores under the floor, and so does every other
    # language: switching to the weak top-1 would decode the window as a translation.
    windows = [
        {"language": "de", "probability": 0.95, "probabilities": {"de": 0.95}, "speech_seconds": 30.0},
        {"language": "en", "probability": 0.3, "probabilities": {"en": 0.3, "de": 0.02}, "speech_seconds": 30.0},
        {"language": "de", "probability": 0.95, "probabilities": {"de": 0.95}, "speech_seconds": 30.0},
    ]

    assert other_languages_heard(windows, "de", 0.9, hold_min=0.05, hold_top=0.5) == {}
    assert other_languages_heard(windows, "de", 0.9, hold_min=0.05) == {"en": 30.0}

def test_from_payload_round_trips_the_derived_fields() -> None:
    report = _report()
    derive_language_facts(report, [_Seg(0.0, 5.0, language="aa", language_probability=0.8)])

    restored = AsrFacts.from_payload(report.as_payload())

    assert restored == report


# ---- the sidecar pin -----------------------------------------------------


def _sidecar(fields: str) -> str:
    return f"---\n{fields}\n---\n\ntext\n"


def test_the_language_pin_reads_the_requested_code() -> None:
    assert preserve.asr_language_pin(_sidecar("asr_language_requested: zz")) == ("zz", None)


def test_the_mode_pin_reads_single_and_multilingual() -> None:
    assert preserve.asr_language_pin(_sidecar("asr_language_mode_requested: multilingual")) == (
        None,
        "multilingual",
    )
    assert preserve.asr_language_pin(_sidecar("asr_language_mode_requested: single")) == (None, "single")


def test_the_language_pin_beats_the_mode_pin() -> None:
    content = _sidecar("asr_language_requested: zz\nasr_language_mode_requested: multilingual")

    assert preserve.asr_language_pin(content) == ("zz", None)


def test_a_pre_pin_multilingual_sidecar_still_pins_the_mode() -> None:
    # Before the mode-requested field existed, only a caller's request wrote mode: multilingual.
    content = _sidecar("asr_language_mode: multilingual\nasr_language_source: requested")

    assert preserve.asr_language_pin(content) == (None, "multilingual")


def test_a_default_run_pins_nothing() -> None:
    content = _sidecar("asr_language_mode: multilingual\nasr_language_source: detected")

    assert preserve.asr_language_pin(content) == (None, None)


def _rendered(**facts) -> dict:
    from evermatter.vault import parse_frontmatter

    before = _sidecar("type: source\nmedia_type: audio\nprocessing_state: pending")
    after = preserve.render_sidecar_extraction(before, text="[0:01] words", engine="test", asr=AsrFacts(**facts))
    return parse_frontmatter(after)[0]


def test_a_cut_span_list_and_a_cut_flag_list_are_recorded_as_cut() -> None:
    fields = _rendered(
        language="aa",
        language_spans=[{"language": "aa", "start": 0.0, "end": 5.0}],
        language_spans_truncated=True,
        flags=[{"reason": "repetition", "start": 0.0, "end": 5.0}],
        flags_truncated=True,
    )

    assert fields["asr_language_spans_truncated"] is True
    assert fields["asr_flags_truncated"] is True


def test_a_whole_span_list_and_a_whole_flag_list_record_no_truncation() -> None:
    fields = _rendered(
        language="aa",
        language_spans=[{"language": "aa", "start": 0.0, "end": 5.0}],
        language_spans_truncated=False,
        flags=[{"reason": "repetition", "start": 0.0, "end": 5.0}],
        flags_truncated=False,
    )

    assert "asr_language_spans_truncated" not in fields
    assert "asr_flags_truncated" not in fields
