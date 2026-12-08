"""Tests for the second held-out run's recipe generators."""

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "speech_languages"))

import gen_recipes_heldout2 as gen  # noqa: E402

ALLOW = [
    "cs_cz", "sk_sk", "pl_pl", "uk_ua", "it_it", "ro_ro",
    "pt_br", "ca_es", "tr_tr", "el_gr", "hu_hu", "sl_si",
]


def _relatives():
    return {
        "cs_cz": ["sk_sk"], "sk_sk": ["cs_cz"], "pl_pl": ["cs_cz"],
        "uk_ua": ["pl_pl"], "it_it": ["ro_ro"], "ro_ro": ["it_it"],
        "pt_br": ["ca_es"], "ca_es": ["pt_br"], "tr_tr": ["az_az"],
        "el_gr": ["it_it"], "hu_hu": ["ro_ro"], "sl_si": ["sk_sk"],
    }


def test_heldout_generator_never_repeats_a_rapid_pair_and_draws_only_allowed_languages():
    recipes = gen.make_heldout_recipes(
        ALLOW,
        _relatives(),
        {"cs", "sk", "pl", "uk", "it", "ro", "pt", "ca", "tr", "el", "hu", "sl", "az"},
        earlier_recipes=[],
        exclude=[],
    )

    counts = Counter(case["category"] for case in recipes["cases"])
    assert counts == {
        "sustained": 12, "quiet_second": 10, "monolingual": 20, "minority": 60,
        "rapid": 60, "noise": 4, "monolingual_long": 3, "switch_lowconf": 2,
    }

    rapid_pairs = []
    minority_pairs = []
    for case in recipes["cases"]:
        configs = [part["config"] for part in case["parts"] if part["type"] == "speech"]
        assert configs and set(configs) <= set(ALLOW) or case["id"].startswith("h2-noise-")
        assert set(configs) <= set(ALLOW)
        if case["category"] == "rapid":
            rapid_pairs.append(frozenset(configs[:2]))
        if case["category"] == "minority":
            minority_pairs.append((configs[0], configs[1]))
    assert len(rapid_pairs) == 60
    assert len(set(rapid_pairs)) == 60
    assert len(minority_pairs) == 60
    assert len(set(minority_pairs)) == 60


def test_heldout_generator_never_reuses_an_earlier_case_id():
    earlier = [{"cases": [{"id": "h2-sustained-cs-sk", "category": "sustained", "parts": []}]}]
    recipes = gen.make_heldout_recipes(
        ALLOW,
        _relatives(),
        {"cs", "sk", "pl", "uk", "it", "ro", "pt", "ca", "tr", "el", "hu", "sl", "az"},
        earlier_recipes=earlier,
        exclude=[],
    )
    ids = [case["id"] for case in recipes["cases"]]
    assert len(ids) == len(set(ids))
    assert "h2-sustained-cs-sk" not in ids



def test_a_language_too_short_for_the_minority_window_leaves_only_that_category():
    starved = "hu_hu"

    def tables_for(recipes):
        tables = {}
        for case in recipes["cases"]:
            for part in case["parts"]:
                if part["type"] != "speech":
                    continue
                seconds = 12 if part["config"] == starved else 7  # 12 s is outside the minority part's 6-9 s
                tables[(part["config"], part["split"])] = [
                    gen.run.Utterance(sid, f"{sid}.wav", "text", "text", seconds * gen.run.SAMPLE_RATE, "FEMALE")
                    for sid in range(1, 400)
                ]
        return tables

    recipes = gen.draw_supplied(
        ALLOW,
        _relatives(),
        {"cs", "sk", "pl", "uk", "it", "ro", "pt", "ca", "tr", "el", "hu", "sl", "az"},
        earlier_recipes=[],
        exclude=[],
        tables_for=tables_for,
    )

    assert recipes["left_out"] == {"minority": [starved]}
    minority = [case for case in recipes["cases"] if case["category"] == "minority"]
    assert len(minority) == 60
    assert all(part["config"] != starved for case in minority for part in case["parts"])
    assert any(part.get("config") == starved for case in recipes["cases"] if case["category"] == "rapid"
               for part in case["parts"])


def _screen_case(case_id, config, language):
    return gen.run.Case(case_id, "screen", Path(f"{case_id}.wav"), {
        "regions": [{"kind": "speech", "language": language, "config": config,
                     "start": 0.0, "end": 8.0, "reference_text": "hello"}],
        "duration_seconds": 8.0,
    })


def _screen_record(case_id, detected, ok=True):
    return {"status": "ok" if ok else "failed", "case_id": case_id,
            "file_language": {"language": detected} if detected else None, "segments": []}


def test_screen_report_counts_a_misdetected_case_and_leaves_a_correct_one_out_of_the_misses():
    cases = [
        _screen_case("screen-cs-1", "cs_cz", "cs"),
        _screen_case("screen-cs-2", "cs_cz", "cs"),
        _screen_case("screen-en-1", "en_us", "en"),
    ]
    records = {
        "screen-cs-1": _screen_record("screen-cs-1", "sk"),
        "screen-cs-2": _screen_record("screen-cs-2", "cs"),
        "screen-en-1": _screen_record("screen-en-1", "en"),
    }
    rows = gen.run.screen_report(cases, records)
    assert rows["cs_cz"]["cases"] == 2
    assert rows["cs_cz"]["misses"] == 1
    assert rows["cs_cz"]["missed_cases"] == ["screen-cs-1"]
    assert rows["en_us"]["misses"] == 0
    assert gen.run.screen_allow_list(rows) == ["en_us"]
