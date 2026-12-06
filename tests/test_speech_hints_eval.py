"""The speech vocabulary hints evaluation harness: the parts whose mistakes would corrupt its results.

Fixtures are invented. Decoding needs a model and runs on a GitHub runner, so a stand-in engine takes its place
here; the packing, the dedupe, the catalogue and the scorer are the real code.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "speech_languages"))

import hints  # noqa: E402
import hints_corpus  # noqa: E402
import hints_score  # noqa: E402
import run  # noqa: E402

LABELS = {"ORG": "organisation", "PERSON": "person"}
SELECTION = {"min_seconds": 2, "max_seconds": 90, "min_words_per_second": 0.1, "max_words_per_second": 5.0}

# Speaker 0 opens, speaker 1 answers. Entity 1 is an organisation, 2 a money amount, 3 a person, 4 spans the
# turn boundary, 5 has no entry in the sidecar.
NLP = """token|speaker|ts|endTs|punctuation|case|tags|wer_tags
Hello|0||||UC|[]|[]
from|0||||LC|[]|[]
Quillfeather|0||||UC|[]|['1']
Labs|0||||UC|[]|['1']
today|0||||LC|[]|['4']
fine|1||||LC|[]|['4']
pay|1||||LC|[]|[]
5|1||||CA|[]|['2']
dollars|1||||LC|[]|['2']
Marta|1||||UC|[]|['3', '5']
"""
SIDECAR = {
    "1": {"entity_type": "ORG"},
    "2": {"entity_type": "MONEY"},
    "3": {"entity_type": "PERSON"},
    "4": {"entity_type": "PERSON"},
}


def rttm(*turns: tuple[float, float, str]) -> str:
    return "".join(f"SPEAKER call 1 {start:.3f} {length:.3f} <NA> <NA> {who} <NA> <NA>\n" for start, length, who in turns)


def excerpts(turns_text: str, nlp: str = NLP) -> list[hints_corpus.Excerpt] | None:
    categories = hints_corpus.name_categories(SIDECAR, LABELS)
    words, turns = hints_corpus.parse_nlp(nlp), hints_corpus.parse_rttm(turns_text)
    return hints_corpus.excerpts_of_call("call", words, turns, categories, SELECTION)


def test_turns_map_and_only_listed_labels_become_terms() -> None:
    found = excerpts(rttm((0.0, 6.0, "0"), (7.0, 8.0, "1")))

    assert [e.turn for e in found] == [0, 1]
    first, second = found
    assert [t["term"] for t in first.terms] == ["Quillfeather Labs"]
    assert first.mentions == ({"term": "Quillfeather Labs", "first": 2, "stop": 4},)
    # Money is not a name, entity 5 has no label, and entity 4 crosses the boundary: only the person remains.
    assert [t["term"] for t in second.terms] == ["Marta"]


def test_call_is_unusable_when_turn_counts_differ() -> None:
    assert excerpts(rttm((0.0, 6.0, "0"), (7.0, 4.0, "1"), (12.0, 3.0, "0"))) is None


def test_call_is_unusable_when_counts_agree_but_speakers_differ() -> None:
    assert excerpts(rttm((0.0, 6.0, "1"), (7.0, 8.0, "0"))) is None


def test_consecutive_segments_of_one_speaker_are_one_turn() -> None:
    turns = hints_corpus.parse_rttm(rttm((0.0, 3.0, "0"), (3.5, 2.5, "0"), (7.0, 8.0, "1")))

    assert [(t.start, t.end, t.speaker) for t in turns] == [(0.0, 6.0, "0"), (7.0, 15.0, "1")]


def test_development_and_held_out_never_share_a_call() -> None:
    def excerpt(call: str, turn: int) -> hints_corpus.Excerpt:
        return hints_corpus.Excerpt(call, turn, 0.0, 30.0, "x", ({"term": "n", "category": "person"},), ())

    # Seven calls of 60 s: development fills with four, held-out is left three calls short of its target.
    eligible = {f"c{i:02d}": [excerpt(f"c{i:02d}", t) for t in range(4)] for i in range(7)}
    selection = {"seed": 1, "target_seconds": 240, "per_call_seconds": 60}

    plan = hints_corpus.plan_split(eligible, [*eligible, "unmapped"], selection)

    assert not set(plan["dev"]) & set(plan["heldout"])
    assert not (set(plan["dev"]) | set(plan["heldout"])) & set(plan["pool"])
    assert plan["seconds"] == {"dev": 240.0, "heldout": 180.0}
    assert "unmapped" in plan["pool"]
    assert plan == hints_corpus.plan_split(eligible, [*eligible, "unmapped"], selection)


def test_held_out_list_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "recipes.json"
    path.write_text(json.dumps({"split": "heldout"}), encoding="utf-8")

    with pytest.raises(SystemExit, match="held-out"):
        hints.load_recipes(path)


def test_language_terms_are_the_longest_distinct_words_in_order_of_first_mention() -> None:
    truth = {"regions": [
        {"kind": "speech", "language": "xx", "reference_text": "Alpha, bravo charlie alpha delta-echo."},
        {"kind": "speech", "language": "yy", "reference_text": "zzzzzzzzzz"},
    ]}

    terms = hints.language_terms(truth, "xx", {"min_characters": 5, "max_terms": 2})

    assert [t["term"] for t in terms] == ["charlie", "delta-echo"]


class StandInEngine:
    """Packs with the real `pack_terms` under a word-count encoder; counts decodes instead of running a model."""

    name = "stand-in"

    def __init__(self, budget: int) -> None:
        self.budget, self.decodes = budget, []

    def pack(self, terms):
        from exomem import speech_hints

        return speech_hints.pack_terms(terms, self.budget, lambda text: text.split())

    def decode(self, case, applied, label):
        self.decodes.append((case.case_id, label))
        return {"record": "case", "case_id": case.case_id, "status": "ok", "wall_seconds": 0.0, "segments": []}


def test_arms_that_pack_the_same_prompt_share_one_decode(tmp_path: Path) -> None:
    truth = {"hints": {"kind": "term", "terms": [{"term": "Alpha Corp"}], "distractors": ["Beta", "Gamma", "Delta"]}}
    case = run.Case("case-1", "terms", tmp_path / "case-1.wav", truth)
    # Budget 2 words: the true term fills it, so "true" and "true+distractors" send the same prompt.
    engine, out = StandInEngine(budget=2), hints.RunFile(tmp_path / "run.jsonl", resume=False)

    plans = hints.run_term_layer(engine, out, [case])

    arms = plans["case-1"]
    assert arms["true"]["key"] == arms["true+distractors"]["key"]
    assert len({a["key"] for a in arms.values()}) == 3  # none, true, distractors
    assert len(engine.decodes) == 3
    hints.run_term_layer(engine, hints.RunFile(tmp_path / "run.jsonl", resume=True), [case])
    assert len(engine.decodes) == 3, "a resumed run repeats no decode"


def test_prior_holds_only_names_a_decode_spelled_right() -> None:
    names = {
        "call-a": [{"term": "Alpha Corp", "category": "organisation"}, {"term": "Beta Labs", "category": "organisation"}],
        "call-b": [{"term": "Gamma Works", "category": "organisation"}],
    }
    before = dict(os.environ)

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        prior = hints.prior_for_call(Path(tmp), "call-a", {"alpha corp"}, names, ["call-a", "call-b"], [1, 5], pages=100)

    assert [t.term for t in prior["terms"][1]] == ["Alpha Corp"]
    assert {t.term for t in prior["terms"][5]} == {"Alpha Corp", "Gamma Works"}
    assert "Beta Labs" not in prior["titles"]
    assert dict(os.environ) == before, "the vault's isolation must not leak into the engine's settings"


def test_vault_pages_cap_what_the_catalogue_can_offer() -> None:
    names = {
        "call-a": [{"term": "Alpha Corp", "category": "organisation"}],
        "call-b": [{"term": "Gamma Works", "category": "organisation"}, {"term": "Delta Inc", "category": "organisation"}],
    }

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        prior = hints.prior_for_call(Path(tmp), "call-a", {"alpha corp"}, names, ["call-a", "call-b"], [5], pages=2)

    assert prior["pages"] == 2
    assert len(prior["titles"]) == 2


def test_term_error_counts_only_mentions_and_other_error_leaves_them_out() -> None:
    reference = "call quillfeather labs about marta today".split()
    mentions = [{"term": "Quillfeather Labs", "first": 1, "stop": 3}, {"term": "Marta", "first": 4, "stop": 5}]

    outcome = hints_score.term_outcomes(reference, "call quill feather labs about martha today".split(), mentions)

    assert outcome == {"mentions": 2, "missed": 2, "other_words": 3, "other_edits": 0}


def test_insertions_count_pool_terms_beyond_what_the_reference_speaks() -> None:
    reference = "we met quillfeather labs once".split()
    hypothesis = "we met quillfeather labs once quillfeather labs and marta".split()

    assert hints_score.insertions(reference, hypothesis, ["Quillfeather Labs", "Marta", "Unused Name"]) == 2


def test_scoring_pairs_each_arm_with_no_hints_and_keeps_a_failed_decode_visible(tmp_path: Path) -> None:
    truth = {
        "case_id": "c1", "category": "terms", "duration_seconds": 5.0,
        "regions": [{"kind": "speech", "language": "en", "config": "x", "start": 0.0, "end": 5.0,
                     "reference_text": "call quillfeather labs today", "scored_wer": True}],
        "hints": {"kind": "term", "terms_language": "en", "terms": [{"term": "Quillfeather Labs", "category": "organisation"}],
                  "mentions": [{"term": "Quillfeather Labs", "first": 1, "stop": 3}], "distractors": ["Other Name"]},
    }
    case = run.Case("c1", "terms", tmp_path / "c1.wav", truth)

    def decode(key: str, text: str, status: str = "ok") -> dict:
        segment = {"start": 0.0, "end": 5.0, "text": text, "language": "en"}
        return {"record": "decode", "case_id": "c1", "key": key, "status": status, "segments": [segment], "windows": []}

    def arm(key: str) -> dict:
        return {"key": key, "applied": [], "dropped": 0, "total": 1, "pool": "terms"}

    runs = {"headers": [], "vaults": {}, "skips": {}, "arms": {"c1": {"engine": "e", "arms": {
        "none": arm("none"), "true": arm("k1"), "distractors": arm("k2")}}},
        "decodes": {("c1", "none"): decode("none", "call quill feather labs today"),
                    ("c1", "k1"): decode("k1", "call quillfeather labs today"),
                    ("c1", "k2"): decode("k2", "", status="failed")}}

    rows = hints_score.case_rows([case], runs)
    summary = hints_score.summarise(rows)["e"]["term"]

    assert {r["arm"]: r["status"] for r in rows} == {"none": "ok", "true": "ok", "distractors": "failed"}
    assert summary["none"]["term_error"]["k"] == 1
    assert summary["true"]["term_error"]["k"] == 0
    assert summary["true"]["term_error_vs_none"]["mean"] == -1.0
    assert "distractors" not in summary


def test_pooling_shards_counts_each_case_once_and_refuses_a_case_in_two_shards(tmp_path: Path) -> None:
    def shard(name: str, case_id: str) -> Path:
        terms = {"mentions": 2, "missed": 1, "other_words": 10, "other_edits": 1}
        row = {"case_id": case_id, "engine": "e", "kind": "term", "arm": "none", "pool": "terms", "status": "ok", "terms": terms,
               "insertions": {"terms": 0}, "generation": {}, "windows": None,
               "regions": {"wrong_language_share": None, "cross_language_cer": None},
               "packing": {"true_total": 1, "true_missing": 0, "applied": [], "dropped": 0}}
        path = tmp_path / name
        path.write_text(json.dumps({"rows": [row]}), encoding="utf-8")
        return path

    first, second, again = shard("a.json", "c1"), shard("b.json", "c2"), shard("c.json", "c1")
    out = tmp_path / "pooled.json"

    hints.cmd_pool(argparse.Namespace(scores=[str(first), str(second)], out=str(out)))
    pooled = json.loads(out.read_text(encoding="utf-8"))["summary"]["e"]["term"]["none"]

    assert pooled["cases"] == 2
    assert pooled["term_error"]["k"] == 2
    with pytest.raises(SystemExit, match="count twice"):
        hints.cmd_pool(argparse.Namespace(scores=[str(first), str(again)], out=str(out)))


def test_one_score_covers_one_engine(tmp_path: Path) -> None:
    files = []
    for engine in ("faster-whisper", "onnx"):
        path = tmp_path / f"{engine}.jsonl"
        path.write_text(json.dumps({"record": "run", "engine": engine}) + "\n", encoding="utf-8")
        files.append(str(path))

    with pytest.raises(SystemExit, match="one engine"):
        hints.cmd_score(argparse.Namespace(cases=str(tmp_path / "none"), runs=files, out=str(tmp_path / "out.json")))
