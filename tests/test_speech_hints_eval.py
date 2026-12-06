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

    # Ten calls of 60 s: development and held-out take four each; the two left over are channel members.
    eligible = {f"c{i:02d}": [excerpt(f"c{i:02d}", t) for t in range(4)] for i in range(10)}
    selection = {"seed": 1, "target_seconds": 240, "per_call_seconds": 60}

    plan = hints_corpus.plan_split(eligible, [*eligible, "unmapped"], selection)

    assert not set(plan["dev"]) & set(plan["heldout"])
    assert not (set(plan["dev"]) | set(plan["heldout"])) & (set(plan["pool"]) | set(plan["members"]))
    assert plan["seconds"] == {"dev": 240.0, "heldout": 240.0}
    assert len(plan["members"]) == 2, "a mapped call that is neither side is decodable, so it is a member, not pool"
    assert plan["pool"] == ["unmapped"]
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
    """Packs with the real `pack_terms` under a word-count encoder; counts decodes instead of running a model.

    `heard` maps a case id to the words its no-hints decode writes; a case not in it decodes to nothing.
    """

    name = "stand-in"

    def __init__(self, budget: int, heard: dict[str, str] | None = None) -> None:
        self.budget, self.heard, self.decodes = budget, heard or {}, []

    def pack(self, terms):
        from exomem import speech_hints

        return speech_hints.pack_terms(terms, self.budget, lambda text: text.split())

    def decode(self, case, applied, label):
        self.decodes.append((case.case_id, label))
        text = self.heard.get(case.case_id, "")
        segments = [{"start": 0.0, "end": 1.0, "text": text}] if text else []
        return {"record": "case", "case_id": case.case_id, "status": "ok", "wall_seconds": 0.0, "segments": segments}


def term_case(directory: Path, call: str, turn: int, half: str | None, text: str, terms: list[str]) -> run.Case:
    """A name-holding excerpt: `text` is the reference, `terms` the names it speaks."""
    case_id = hints.case_id_of(call, turn)
    entries = [{"term": term, "category": "organisation"} for term in terms]
    mentions = hints.mentions_of(run.normalise(text).split(), entries)
    block = hints.hints_block("member" if half is None else "term", "en", entries, mentions, ["Zeta Co"], call, turn, half)
    wav = directory / f"{case_id}.wav"
    wav.write_bytes(case_id.encode())
    truth = {"regions": [{"kind": "speech", "language": "en", "reference_text": text}], "hints": block}
    return run.Case(case_id, "terms", wav, truth)


def test_arms_that_pack_the_same_prompt_share_one_decode(tmp_path: Path) -> None:
    case = term_case(tmp_path, "call-a", 0, "earlier", "we met alpha corp", ["Alpha Corp"])
    case.truth["hints"]["distractors"] = ["Beta", "Gamma", "Delta"]
    # Budget 2 words: the true term fills it, so "true" and "true+distractors" send the same prompt.
    engine, out = StandInEngine(budget=2), hints.RunFile(tmp_path / "run.jsonl", resume=False)

    plans = hints.run_term_layer(engine, out, [case])

    arms = plans[case.case_id]
    assert arms["true"]["key"] == arms["true+distractors"]["key"]
    assert len({a["key"] for a in arms.values()}) == 3  # none, true, distractors
    assert len(engine.decodes) == 3
    hints.run_term_layer(engine, hints.RunFile(tmp_path / "run.jsonl", resume=True), [case])
    assert len(engine.decodes) == 3, "a resumed run repeats no decode"


# Two development turns of call-a (the earlier one teaches, the later one tests), one member call.
NAMES = {
    "calls": {
        "call-a": [{"term": "Alpha Corp", "category": "organisation"}, {"term": "Beta Labs", "category": "organisation"}],
        "call-b": [{"term": "Gamma Works", "category": "organisation"}, {"term": "Delta Inc", "category": "organisation"}],
    },
    "dev_calls": ["call-a"], "member_calls": ["call-b"], "pool_calls": [],
    "turns": {"call-a": [0, 1], "call-b": [0]},
    "channels": {"seed": 1, "sizes": [1, 5], "vault_pages": [100]},
}
HEADER = {"engine": "stand-in", "model": "tiny"}


def members_stage_run(directory: Path, right: list[str], wav_sha: str = "x") -> Path:
    """What a members-stage dispatch leaves for call-b's one turn: a run file whose no-hints decode names what it got right."""
    directory.mkdir()
    records = [
        {"record": "run", **HEADER, "repo_head": "abc"},
        {"record": "decode", "case_id": "hints-call-b-t000", "key": "none", "status": "ok", "engine": "stand-in",
         "wav_sha256": wav_sha, "right": right, "segments": []},
    ]
    (directory / "hints-stand-in-x.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return directory


def test_prior_holds_only_names_a_decode_spelled_right() -> None:
    before = dict(os.environ)

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        right = {"call-a": {"alpha corp"}, "call-b": {"gamma works"}}
        prior = hints.prior_for_call(Path(tmp), ["call-a", "call-b"], right, NAMES["calls"], [1, 5], pages=100)

    assert [t.term for t in prior["terms"][1]] == ["Alpha Corp"]
    assert {t.term for t in prior["terms"][5]} == {"Alpha Corp", "Gamma Works"}, "Delta Inc was misspelled in call-b's decode"
    assert not {"Beta Labs", "Delta Inc"} & set(prior["titles"]), "a name no decode spelled right has no page either"
    assert prior["members"] == {1: 1, 5: 2}
    assert dict(os.environ) == before, "the vault's isolation must not leak into the engine's settings"


def test_vault_pages_cap_what_the_catalogue_can_offer() -> None:
    right = {"call-a": {"alpha corp"}, "call-b": {"gamma works", "delta inc"}}

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        prior = hints.prior_for_call(Path(tmp), ["call-a", "call-b"], right, NAMES["calls"], [5], pages=2)

    assert prior["pages"] == 2
    assert len(prior["titles"]) == 2


def test_channel_prior_reads_members_from_seeded_decodes_and_the_test_call_from_its_own(tmp_path: Path) -> None:
    earlier = term_case(tmp_path, "call-a", 0, "earlier", "we met alpha corp and beta labs", ["Alpha Corp", "Beta Labs"])
    later = term_case(tmp_path, "call-a", 1, "later", "alpha corp again", ["Alpha Corp"])
    # The earlier excerpt's decode got Alpha Corp right and Beta Labs wrong.
    engine = StandInEngine(budget=50, heard={earlier.case_id: "we met alpha corp and beta lab"})
    out = hints.RunFile(tmp_path / "run.jsonl", resume=False)
    out.seed(members_stage_run(tmp_path / "members", ["gamma works"]), HEADER)

    plans = hints.run_term_layer(engine, out, [earlier, later])
    hints.run_catalogue_layer(engine, out, [earlier, later], plans, NAMES)

    vault = next(r for r in map(json.loads, out.path.read_text(encoding="utf-8").splitlines()) if r["record"] == "vault")
    assert sorted(vault["titles"]) == ["Alpha Corp", "Gamma Works"]
    assert vault["members"] == {"1": 1, "5": 2}
    offered = {e["term"] for e in plans[later.case_id]["catalogue-c5-v100"]["applied"]}
    assert offered == {"Alpha Corp", "Gamma Works"}


def test_a_channel_with_undecoded_members_gets_no_prior_and_names_them(tmp_path: Path) -> None:
    earlier = term_case(tmp_path, "call-a", 0, "earlier", "we met alpha corp", ["Alpha Corp"])
    later = term_case(tmp_path, "call-a", 1, "later", "alpha corp again", ["Alpha Corp"])
    engine, out = StandInEngine(budget=50), hints.RunFile(tmp_path / "run.jsonl", resume=False)

    with pytest.raises(SystemExit, match=r"call-b \(1 of 1 turns\).*never falls back to true names"):
        hints.refuse_unfinished_channels(out, NAMES, [earlier, later])

    with pytest.raises(SystemExit, match="call-b"):
        hints.run_catalogue_layer(engine, out, [earlier, later], {}, NAMES)
    assert engine.decodes == [], "nothing was decoded for a prior that cannot be built"


def test_a_seeded_no_hints_decode_is_reused_not_repeated(tmp_path: Path) -> None:
    case = term_case(tmp_path, "call-b", 0, None, "we met gamma works", ["Gamma Works"])
    engine, out = StandInEngine(budget=50), hints.RunFile(tmp_path / "run.jsonl", resume=False)
    sha = run.sha256_file(case.wav)
    out.seed(members_stage_run(tmp_path / "members", ["gamma works"], wav_sha=sha), HEADER)

    hints.run_term_layer(engine, out, [case])

    assert engine.decodes == [], "the member case has only the no-hints arm, and it was decoded in the members stage"
    assert out.none_decode(case.case_id)["right"] == ["gamma works"]
    written = [json.loads(line) for line in out.path.read_text(encoding="utf-8").splitlines()]
    assert [r["reused"] for r in written if r["record"] == "decode"] == [True]


def test_a_seed_of_other_audio_or_another_engine_is_refused(tmp_path: Path) -> None:
    case = term_case(tmp_path, "call-b", 0, None, "we met gamma works", ["Gamma Works"])
    engine, out = StandInEngine(budget=50), hints.RunFile(tmp_path / "run.jsonl", resume=False)
    out.seed(members_stage_run(tmp_path / "members", ["gamma works"], wav_sha="not-this-audio"), HEADER)

    with pytest.raises(SystemExit, match="other audio"):
        hints.run_term_layer(engine, out, [case])

    with pytest.raises(SystemExit, match="same engine and model"):
        hints.RunFile(tmp_path / "other.jsonl", resume=False).seed(tmp_path / "members", {**HEADER, "engine": "onnx"})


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
