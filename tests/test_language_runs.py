"""Which language of a declared set each stretch of a recording takes.

`assign` is pure, so these tests plant the model's probabilities for each window. No speech model loads.
"""

import pytest

from evermatter.language_runs import Thresholds, Window, assign

RULE = Thresholds(min_vote_seconds=3, switch_margin=0.5, max_gap_seconds=2, max_run_seconds=30)
SET = ("et", "en")


def _say(language: str, start: float, seconds: float = 10, *, sure: float = 0.9) -> Window:
    """A window in which `language` is clearly spoken and the rest of the set gets what is left."""
    others = {other: (1 - sure) / max(len(SET) - 1, 1) for other in SET if other != language}
    return Window(start, start + seconds, {language: sure, **others})


def _runs(assignment) -> list[tuple[str, float, float]]:
    return [(run.language, run.start, run.end) for run in assignment.runs]


def test_a_long_stretch_in_the_other_language_switches_and_each_language_keeps_its_runs() -> None:
    windows = [_say("et", 0), _say("et", 10), _say("en", 20), _say("en", 30), _say("et", 40)]

    result = assign(windows, SET, RULE)

    assert result.switched
    assert _runs(result) == [("et", 0, 20), ("en", 20, 40), ("et", 40, 50)]
    assert result.speech_seconds == {"et": 30, "en": 20}


def test_a_short_burst_of_the_other_language_does_not_switch() -> None:
    # A two second "okay" is too short to vote, however sure the model is of it.
    windows = [_say("et", 0), _say("en", 10, 2, sure=0.99), _say("et", 12), _say("et", 22)]

    result = assign(windows, SET, RULE)

    assert not result.switched and result.language == "et"
    assert result.speech_seconds == {"et": 32, "en": 0}  # the short burst stays in the language it sits in


def test_a_window_the_model_is_unsure_of_keeps_the_language_it_is_in() -> None:
    unsure = Window(10, 20, {"et": 0.45, "en": 0.4})  # a lead of 0.05 is not the margin
    windows = [_say("et", 0), unsure, _say("et", 20)]

    result = assign(windows, SET, RULE)

    assert result.language == "et"
    assert _runs(result) == [("et", 0, 30)]


def test_noise_that_gives_every_language_a_low_probability_never_switches() -> None:
    # The model's probabilities are not rescaled to the set: 0.05 against 0.01 is not a lead of the margin.
    noise = Window(10, 20, {"et": 0.01, "en": 0.05})

    result = assign([_say("et", 0), noise, _say("et", 20)], SET, RULE)

    assert result.language == "et"


def test_windows_before_the_first_sure_window_take_its_language() -> None:
    hesitant = Window(0, 10, {"et": 0.4, "en": 0.35})
    windows = [hesitant, _say("en", 10), _say("en", 20)]

    result = assign(windows, SET, RULE)

    assert result.language == "en"
    assert _runs(result) == [("en", 0, 30)]


def test_a_recording_with_no_sure_window_takes_the_language_that_leads_most_windows() -> None:
    windows = [
        Window(0, 10, {"et": 0.4, "en": 0.3}),
        Window(10, 20, {"et": 0.3, "en": 0.4}),
        Window(20, 30, {"et": 0.35, "en": 0.4}),
    ]

    result = assign(windows, SET, RULE)

    assert not result.switched and result.language == "en"
    assert _runs(result) == [("en", 0, 30)]


def test_a_recording_where_no_window_is_long_enough_to_vote_takes_the_likeliest_language_of_the_set() -> None:
    """Catches short phrases leaving the set, or a long phrase outweighed by a count of short ones."""
    windows = [_say("et", 0, 2), _say("en", 5, 1), _say("en", 7, 0.5)]

    result = assign(windows, SET, RULE)

    assert not result.voted and result.language == "et" and not result.switched
    assert result.speech_seconds == {"et": 3.5, "en": 0.0}


def test_a_recording_with_no_speech_holds_zero_seconds_in_every_language_of_the_set() -> None:
    result = assign([], SET, RULE)

    assert not result.voted and result.rule == "none" and result.runs == ()
    assert result.speech_seconds == {"et": 0.0, "en": 0.0}


@pytest.mark.parametrize(
    ("windows", "rule", "votes"),
    [
        ([_say("et", 0), _say("en", 10)], "lead", 2),
        ([Window(0, 10, {"et": 0.4, "en": 0.3}), Window(10, 20, {"et": 0.3, "en": 0.4})], "most_often_ahead", 2),
        ([_say("et", 0, 2), _say("en", 5, 1)], "likeliest", 0),
        ([], "none", 0),
    ],
)
def test_the_assignment_names_the_rule_that_chose_the_opening_and_how_many_windows_voted(
    windows, rule: str, votes: int
) -> None:
    """Catches a sidecar that cannot tell a sure opening from a fallback when a language comes out wrong."""
    result = assign(windows, SET, RULE)

    assert (result.rule, result.voting_windows) == (rule, votes)


def test_a_gap_longer_than_the_bound_splits_a_language_into_two_clips() -> None:
    windows = [_say("et", 0), _say("et", 13), _say("et", 23)]  # 3 seconds of silence, then none

    result = assign(windows, SET, RULE)

    assert _runs(result) == [("et", 0, 10), ("et", 13, 33)]


def test_a_run_is_cut_at_the_longest_stretch_the_engine_reads_in_one_clip() -> None:
    windows = [_say("et", 10 * index) for index in range(5)]  # 50 seconds without a pause

    result = assign(windows, SET, RULE)

    assert _runs(result) == [("et", 0, 30), ("et", 30, 50)]


def test_with_three_languages_a_switch_needs_a_lead_over_each_of_the_other_two() -> None:
    declared = ("et", "en", "fi")
    first = Window(0, 10, {"et": 0.9, "en": 0.05, "fi": 0.05})
    close_to_one = Window(10, 20, {"et": 0.1, "en": 0.5, "fi": 0.4})  # leads fi by only 0.1
    clear = Window(20, 30, {"et": 0.05, "en": 0.9, "fi": 0.05})

    result = assign([first, close_to_one, clear], declared, RULE)

    assert _runs(result) == [("et", 0, 20), ("en", 20, 30)]
    assert result.speech_seconds == {"et": 20, "en": 10, "fi": 0}


def test_with_three_languages_the_opening_is_decided_by_the_same_lead() -> None:
    declared = ("et", "en", "fi")
    close_to_one = Window(0, 10, {"et": 0.5, "en": 0.1, "fi": 0.4})
    clear = Window(10, 20, {"et": 0.05, "en": 0.05, "fi": 0.9})

    result = assign([close_to_one, clear], declared, RULE)

    assert result.language == "fi"  # the first window is no opening, so it takes the language that opens


@pytest.mark.parametrize("language", ["et", "en"])
def test_the_order_of_the_set_never_decides_a_sure_window(language: str) -> None:
    assert assign([_say(language, 0)], SET, RULE).language == language
    assert assign([_say(language, 0)], SET[::-1], RULE).language == language
