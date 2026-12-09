"""Tests for the language map probe's scoring (`map_score.py`): kill parts, name checks and the verdict."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "speech_languages"))

import map_score  # noqa: E402

PARTS = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "speech_languages" / "map-parts.json")
                   .read_text(encoding="utf-8"))


def truth(*regions, duration=None):
    return {"regions": [{"kind": "speech", "start": a, "end": b, "language": lang} for a, b, lang in regions],
            "duration_seconds": duration or regions[-1][1]}


def record(*segments):
    timeline = [{"start": a, "end": b, "language": lang} for a, b, lang in segments]
    return {"timeline": timeline, "languages": sorted({seg["language"] for seg in timeline}),
            "wall": {"vad": 1.0, "screen": 0.5, "naming": 0.2, "boundary": 0.1, "map": 0.05}, "gpu": None}


def test_one_language_check_needs_the_true_name_unless_the_case_is_exempt():
    hindi = truth((0, 60, "hi"))

    assert map_score.one_language_ok(record((0, 60, "hi")), hindi, exempt=False)
    assert not map_score.one_language_ok(record((0, 60, "ur")), hindi, exempt=False)
    assert not map_score.one_language_ok(record((0, 30, "hi"), (30, 60, "ur")), hindi, exempt=False)
    assert map_score.one_language_ok(record((0, 60, "sw")), hindi, exempt=True)
    assert not map_score.one_language_ok(record((0, 30, "sw"), (30, 60, "sn")), hindi, exempt=True)


def test_a_passage_passes_only_when_half_of_it_is_under_its_own_name():
    # Host English, a Hindi passage from 20 to 30 s, English again.
    case = truth((0, 10, "en"), (10, 20, "en"), (20, 30, "hi"), (30, 40, "en"))

    assert map_score.passages_ok(record((0, 26, "en"), (26, 40, "hi")), case, 0.5) is False  # Hindi holds 4 s of 10 s
    assert map_score.passages_ok(record((0, 22, "en"), (22, 35, "hi"), (35, 40, "en")), case, 0.5) is True
    assert map_score.passages_ok(record((0, 20, "en"), (20, 30, "ur"), (30, 40, "en")), case, 0.5) is False


def test_regression_case_fails_on_a_language_outside_the_truth_even_when_every_block_is_covered():
    switching = truth((0, 20, "en"), (20, 40, "hi"))

    assert map_score.every_block_ok(record((0, 20, "en"), (20, 40, "hi")), switching, 0.5)
    assert not map_score.every_block_ok(record((0, 20, "en"), (20, 38, "hi"), (38, 40, "ur")), switching, 0.5)
    assert not map_score.every_block_ok(record((0, 40, "en")), switching, 0.5)


def test_keyed_switch_needs_a_map_change_between_the_same_languages_within_the_window():
    key = truth((0, 12, "et"), (12, 30, "en"))

    assert map_score.keyed_ok(record((0, 14.5, "et"), (14.5, 30, "en")), key, 3.0)
    assert not map_score.keyed_ok(record((0, 16, "et"), (16, 30, "en")), key, 3.0)
    assert not map_score.keyed_ok(record((0, 12, "en"), (12, 30, "et")), key, 3.0)
    assert not map_score.keyed_ok(record((0, 12, "et"), (12, 25, "en"), (25, 30, "fi")), key, 3.0)


def test_a_part_with_a_missing_record_fails_that_case_and_a_short_case_set_is_incomplete():
    cases = {"a": truth((0, 10, "en")), "b": truth((0, 10, "hi"))}
    records = {"a": record((0, 10, "en"))}

    def check(case_id, rec, tru):
        return map_score.one_language_ok(rec, tru, exempt=False)

    full = map_score.count_part(cases, records, expected=2, required_share=1.0, check=check)
    short = map_score.count_part(cases, records, expected=3, required_share=1.0, check=check)
    half = map_score.count_part(cases, records, expected=None, required_share=0.5, check=check)

    assert (full["state"], full["passed"], full["missing_records"]) == ("fail", 1, ["b"])
    assert short["state"] == "incomplete"
    assert (half["state"], half["required"]) == ("pass", 1)


def test_cost_counts_screen_naming_boundary_and_map_seconds_but_not_vad_against_the_baseline_wall():
    records = {("built", "a"): record((0, 10, "en")), ("built", "b"): record((0, 10, "hi"))}
    for key, peak in ((("built", "a"), 7000), (("built", "b"), 7100)):
        records[key]["gpu"] = {"a0_peak_mib": peak}
    baseline = {"arm": "A0", "cases": {("built", "a"): {"wall": 6.0, "peak": 7050},
                                       ("built", "b"): {"wall": 6.0, "peak": 7200}}}
    spec = PARTS["parts"]["4"]

    gpu = map_score.cost_part(records, baseline, spec, "gpu")
    records[("built", "b")]["gpu"]["a0_peak_mib"] = 7300
    higher_peak = map_score.cost_part(records, baseline, spec, "gpu")

    # (0.5 + 0.2 + 0.1 + 0.05) * 2 = 1.7 s of 12 s: 0.1417, just over 0.14.
    assert (gpu["cost_share"], gpu["vad_seconds_not_counted"], gpu["state"]) == (0.1417, 2.0, "fail")
    assert higher_peak["a0_peak_after_map_mib"] == 7300
    baseline["cases"] = {key: {**value, "wall": 7.0} for key, value in baseline["cases"].items()}
    assert map_score.cost_part(records, baseline, spec, "cpu")["state"] == "pass"
    assert map_score.cost_part(records, baseline, spec, "gpu")["state"] == "fail"  # the A0 peak rose past 7200


def test_verdict_does_not_clear_a_class_while_part_five_is_untested():
    passing = {number: {"state": "pass"} for number in ("1", "2", "3", "4")}
    groups = [{"device_class": "gpu", "map": "W", "setting": "max6-floor0.2", "parts": {**passing, "5": {"state": "untested"}}},
              {"device_class": "cpu", "map": "E", "setting": "max6-floor0.2",
               "parts": {**passing, "2": {"state": "fail"}, "5": {"state": "untested"}}}]

    calls = map_score.verdict(groups)

    assert calls["gpu"]["passing_1_to_4"] == ["W max6-floor0.2"] and calls["gpu"]["passing_all"] == []
    assert "not cleared" in calls["gpu"]["call"]
    assert calls["cpu"]["call"].startswith("dead")


def test_key_lines_read_seconds_and_minutes_and_refuse_lines_out_of_time_order(tmp_path):
    import run

    good = tmp_path / "a.key.txt"
    good.write_text("# clip a\n0 et Tere.\n0:35 en Hello there.\n1:02.5 et Aitäh.\n", encoding="utf-8")
    backwards = tmp_path / "b.key.txt"
    backwards.write_text("10 et Tere.\n5 en Hello.\n", encoding="utf-8")

    assert [(line["start"], line["language"]) for line in run.read_key(good)] == [(0.0, "et"), (35.0, "en"), (62.5, "et")]
    with pytest.raises(SystemExit, match="in time order"):
        run.read_key(backwards)
