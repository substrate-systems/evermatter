"""Tests for the held-out runs' recipe generators."""

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "speech_languages"))

import gen_recipes_heldout as gen  # noqa: E402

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
        spec=gen.RUNS["heldout-2"],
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
        spec=gen.RUNS["heldout-2"],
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
        spec=gen.RUNS["heldout-2"],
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


def test_the_run_two_spec_still_describes_the_committed_heldout_2_recipe():
    spec = gen.RUNS["heldout-2"]
    committed = gen.load_json(gen.HERE / "recipes-heldout-2.json")
    drawn = gen.make_heldout_recipes(ALLOW, _relatives(), {"cs", "sk", "pl", "uk", "it", "ro", "pt", "ca", "tr",
                                                            "el", "hu", "sl", "az"},
                                     spec=spec, earlier_recipes=[], exclude=[])

    assert (drawn["name"], drawn["description"]) == (committed["name"], committed["description"])
    assert [case["seed"] for case in committed["cases"]] == [
        spec.seed0 + number for number in range(1, len(committed["cases"]) + 1)]
    assert all(case["id"].startswith(f"{spec.prefix}-") for case in committed["cases"])
    earlier_names = {gen.load_json(gen.HERE / name)["name"] for name in spec.earlier}
    spent_by = {name for entry in committed["exclude"] if entry["reason"].startswith("spent by ")
                for name in entry["reason"].removeprefix("spent by ").split("+")}
    assert spent_by == earlier_names


def test_a_run_three_draw_never_reuses_a_run_two_sentence_id_or_case_id(monkeypatch):
    # Synthetic FLEURS tables stand in for the download: every config offers the same 7 s ids.
    def fake_fetch(rel_path, root, sources):
        return Path(rel_path)

    def fake_read_tsv(path):
        return [gen.run.Utterance(sid, f"{sid}.wav", "text", "text", 7 * gen.run.SAMPLE_RATE, "FEMALE")
                for sid in range(1, 900)]

    monkeypatch.setattr(gen.run, "fetch", fake_fetch)
    monkeypatch.setattr(gen.run, "read_tsv", fake_read_tsv)
    root = Path("unused-root")
    spec = gen.RUNS["heldout-3"]

    run2 = gen.load_json(gen.HERE / "recipes-heldout-2.json")
    run2_used = {(entry["config"], entry["sentence_id"]) for entry in
                 gen.plan_entries(run2, gen.supply_check(run2, gen.load_tables(run2, root)), "run 2")}
    exclude = gen.merge_exclude(gen.spent_entries(root, spec.earlier))
    assert run2_used <= {(entry["config"], entry["sentence_id"]) for entry in exclude}

    recipes = gen.draw_supplied(
        ALLOW, _relatives(), {"cs", "sk", "pl", "uk", "it", "ro", "pt", "ca", "tr", "el", "hu", "sl", "az"},
        spec=spec, earlier_recipes=gen.load_earlier_recipes(spec), exclude=exclude,
        tables_for=lambda drawn: gen.load_tables(drawn, root))
    run3_used = {(entry["config"], entry["sentence_id"]) for entry in
                 gen.plan_entries(recipes, gen.supply_check(recipes, gen.load_tables(recipes, root)), "run 3")}

    assert run3_used and not run3_used & run2_used
    assert not {case["id"] for case in recipes["cases"]} & {case["id"] for case in run2["cases"]}
