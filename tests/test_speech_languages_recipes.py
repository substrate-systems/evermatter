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
