"""The speech vocabulary hints evaluation harness: the parts whose mistakes would corrupt its results.

Fixtures are invented. Decoding needs a model and runs on a GitHub runner, so a stand-in engine takes its place
here; the packing, the dedupe, the catalogue and the scorer are the real code.
"""

from __future__ import annotations

import argparse
import json
import os
import random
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


def test_a_script_without_spaces_gives_no_clause_as_a_term_and_hands_the_terms_to_the_other_language() -> None:
    # Han text has no spaces between words, so a space-split token is a whole clause: it must never become a term,
    # and a case whose pick is that language takes its terms from its other language.
    truth = {"regions": [
        {"kind": "speech", "language": "xx", "reference_text": "西班牙人开始了长达三个世纪的殖民时期 Moldova"},
        {"kind": "speech", "language": "yy", "reference_text": "the colonial period lasted centuries"},
    ]}

    assert [t["term"] for t in hints.language_terms(truth, "xx", {"min_characters": 7, "max_terms": 12})] == ["Moldova"]
    assert hints.terms_language(truth, "xx") == "yy"
    assert hints.terms_language(truth, "yy") == "yy"


class StandInEngine:
    """Packs with the real `pack_terms` under a word-count encoder; counts decodes instead of running a model.

    `heard` maps a case id to the words its no-hints decode writes; a case not in it decodes to nothing.
    """

    name = "stand-in"

    def __init__(self, budget: int, heard: dict[str, str] | None = None) -> None:
        self.budget, self.heard, self.decodes = budget, heard or {}, []

    def pack(self, terms):
        from evermatter import speech_hints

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
    truth = {"duration_seconds": 5.0,
             "regions": [{"kind": "speech", "language": "en", "config": "x", "start": 0.0, "end": 5.0,
                          "reference_text": text, "scored_wer": True}], "hints": block}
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


def members_stage_run(directory: Path, right: list[str], wav_sha: str = "x", case_id: str = "hints-call-b-t000",
                      segments: list | None = None) -> Path:
    """What a members-stage dispatch leaves for a call's turn: a run file whose no-hints decode names what it got right."""
    directory.mkdir()
    records = [
        {"record": "run", **HEADER, "repo_head": "abc"},
        {"record": "decode", "case_id": case_id, "key": "none", "status": "ok", "engine": "stand-in",
         "wav_sha256": wav_sha, "right": right, "segments": segments or []},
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


def test_a_seed_of_other_audio_or_another_engine_is_refused(tmp_path: Path) -> None:
    case = term_case(tmp_path, "call-b", 0, None, "we met gamma works", ["Gamma Works"])
    out = hints.RunFile(tmp_path / "run.jsonl", resume=False)
    out.seed(members_stage_run(tmp_path / "members", ["gamma works"], wav_sha="not-this-audio"), HEADER)

    with pytest.raises(SystemExit, match="other audio"):
        hints.member_right(out, NAMES, ["call-b"], "call-a", {case.case_id: case.wav})

    with pytest.raises(SystemExit, match="same engine and model"):
        hints.RunFile(tmp_path / "other.jsonl", resume=False).seed(tmp_path / "members", {**HEADER, "engine": "onnx"})


def test_none_decodes_in_the_same_job_and_never_comes_from_a_seed(tmp_path: Path) -> None:
    # A members-stage file holding this case's no-hints decode may feed channel priors, but the case's own
    # `none` arm still decodes here: every arm of a case comes from one runner.
    case = term_case(tmp_path, "call-a", 0, "earlier", "we met alpha corp", ["Alpha Corp"])
    engine, out = StandInEngine(budget=50, heard={case.case_id: "we met alpha corp"}), hints.RunFile(
        tmp_path / "run.jsonl", resume=False)
    out.seed(members_stage_run(tmp_path / "members", ["alpha corp"], case_id=case.case_id,
                               segments=[{"start": 0.0, "end": 1.0, "text": "we met alpha corp"}]), HEADER)

    hints.run_term_layer(engine, out, [case])

    assert engine.decodes[0] == (case.case_id, "none")
    written = [json.loads(line) for line in out.path.read_text(encoding="utf-8").splitlines()]
    none_record = next(r for r in written if r["record"] == "decode" and r["key"] == "none")
    assert "reused" not in none_record
    assert none_record["runner"]["cpu"] and none_record["runner"]["cpus"]
    assert none_record["seeded_identical"] is True
    assert none_record["right"] == ["alpha corp"]
    assert out.none_decode(case.case_id) is none_record or out.none_decode(case.case_id) == none_record


def test_resume_redecodes_every_arm_of_a_case_that_is_not_complete(tmp_path: Path) -> None:
    case = term_case(tmp_path, "call-a", 0, "earlier", "we met alpha corp", ["Alpha Corp"])
    done = term_case(tmp_path, "call-c", 0, "earlier", "we met delta inc", ["Delta Inc"])
    engine = StandInEngine(budget=50)

    def keys_of(subject) -> dict:
        return {name: hints.plan_arm(engine, terms, "terms")["key"] for name, terms in hints.term_arms(subject.truth["hints"]).items()}

    keys, done_keys = keys_of(case), keys_of(done)
    path = tmp_path / "run.jsonl"
    records = [
        {"record": "run", **HEADER},
        {"record": "arms", "case_id": case.case_id, "engine": "stand-in",
         "arms": {name: {"key": key} for name, key in keys.items()}},
        {"record": "decode", "case_id": case.case_id, "key": "none", "status": "ok", "segments": [], "right": []},
        {"record": "decode", "case_id": case.case_id, "key": keys["true"], "status": "ok", "segments": []},
        {"record": "arms", "case_id": done.case_id, "engine": "stand-in",
         "arms": {name: {"key": key} for name, key in done_keys.items()}},
        *[{"record": "decode", "case_id": done.case_id, "key": key, "status": "ok", "segments": []}
          for key in done_keys.values()],
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    out = hints.RunFile(path, resume=True)
    hints.run_term_layer(engine, out, [case, done])

    decoded = {(case_id, key) for case_id, key in engine.decodes}
    assert decoded == {(case.case_id, key) for key in keys.values()}, \
        "an incomplete case re-decodes every arm, none included, so its arms come from one runner"
    written = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert sum(1 for r in written if r["record"] == "decode" and r["case_id"] == case.case_id and r["key"] == "none") == 2
    assert not {case_id for case_id, _ in engine.decodes} & {done.case_id}, "a complete case stays decoded"


def test_the_scoped_vocabulary_is_the_calls_names_in_a_reproducible_order(tmp_path: Path) -> None:
    first = hints.scoped_terms(NAMES["calls"]["call-a"], 7, "call-a")

    assert first == hints.scoped_terms(NAMES["calls"]["call-a"], 7, "call-a"), "a second build shuffles the same"
    assert {e["term"] for e in first} == {"Alpha Corp", "Beta Labs"}, \
        "the vocabulary is the call's own names, deduplicated — never another call's"

    case = term_case(tmp_path, "call-a", 0, "earlier", "we met alpha corp", ["Alpha Corp"])
    case.truth["hints"]["scoped"] = {"seed": 7, "terms": first}

    arms = hints.term_arms(case.truth["hints"])

    assert [t.term for t in arms["vocabulary-scoped"]] == [e["term"] for e in first]
    assert {t.source for t in arms["vocabulary-scoped"]} == {"vocabulary_scoped"}


def test_arms_decodes_only_the_named_arms_and_always_none(tmp_path: Path) -> None:
    case = term_case(tmp_path, "call-a", 0, "earlier", "we met alpha corp", ["Alpha Corp"])
    case.truth["hints"]["scoped"] = {"seed": 7, "terms": [{"term": "Alpha Corp", "category": "organisation"},
                                                        {"term": "Beta Labs", "category": "organisation"}]}
    member = term_case(tmp_path, "call-b", 0, None, "we met gamma works", ["Gamma Works"])
    engine, out = StandInEngine(budget=50), hints.RunFile(tmp_path / "run.jsonl", resume=False)
    arm_names = hints.select_arm_names(["vocabulary-scoped"])

    plans = hints.run_term_layer(engine, out, [case, member], arm_names=arm_names)

    arms = plans[case.case_id]
    assert set(arms) == {"none", "vocabulary-scoped"}, "the selection decodes no arm it did not name"
    assert set(plans[member.case_id]) == {"none"}, "a member case never has the vocabulary arm"
    scoped_key = arms["vocabulary-scoped"]["key"]
    assert engine.decodes == [(case.case_id, "none"), (case.case_id, scoped_key), (member.case_id, "none")]
    assert {e["source"] for e in arms["vocabulary-scoped"]["applied"]} == {"vocabulary_scoped"}

    hints.run_term_layer(engine, hints.RunFile(tmp_path / "run.jsonl", resume=True), [case, member],
                         arm_names=arm_names)
    assert len(engine.decodes) == 3, "a resumed run over the same arms repeats no decode"


def test_resume_judges_a_case_complete_over_the_selected_arms(tmp_path: Path) -> None:
    # The file's recorded plan covers every arm but only `none` and `vocabulary-scoped` decoded; a resume that
    # selects those two treats the case as done and does not re-decode for the unselected arms.
    case = term_case(tmp_path, "call-a", 0, "earlier", "we met alpha corp", ["Alpha Corp"])
    case.truth["hints"]["scoped"] = {"seed": 7, "terms": [{"term": "Beta Labs", "category": "organisation"}]}
    engine = StandInEngine(budget=50)
    keys = {name: hints.plan_arm(engine, terms, "terms")["key"]
            for name, terms in hints.term_arms(case.truth["hints"]).items()}
    path = tmp_path / "run.jsonl"
    records = [
        {"record": "run", **HEADER},
        {"record": "arms", "case_id": case.case_id, "engine": "stand-in",
         "arms": {name: {"key": key} for name, key in keys.items()}},
        {"record": "decode", "case_id": case.case_id, "key": "none", "status": "ok", "segments": [], "right": []},
        {"record": "decode", "case_id": case.case_id, "key": keys["vocabulary-scoped"], "status": "ok",
         "segments": []},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    hints.run_term_layer(engine, hints.RunFile(path, resume=True), [case],
                         arm_names=hints.select_arm_names(["vocabulary-scoped"]))

    assert engine.decodes == [], "the missing `true` arm is not this run's, so nothing re-decodes"


def test_distractor_seeds_decode_each_draw_and_the_score_averages_per_case(tmp_path: Path) -> None:
    case = term_case(tmp_path, "call-a", 0, "earlier", "we met alpha corp", ["Alpha Corp"])
    reference = hints_score.reference_words(case.truth)
    pool = ["Bramble Foods", "Candlelight Media", "Dunmore Group", "Eastvale Partners"]
    draw_zero = hints.draw_distractors(case.case_id, [{"term": "Alpha Corp"}], reference, pool, 7, 2)
    case.truth["hints"]["distractors"] = draw_zero
    case.truth["hints"]["draw"] = {"seed": 7, "count": 2, "pool": pool, "excluded": ["alpha corp"]}
    engine, out = StandInEngine(budget=50), hints.RunFile(tmp_path / "run.jsonl", resume=False)

    plans = hints.run_term_layer(engine, out, [case], draws=3)

    arms = plans[case.case_id]
    assert [name for name in arms if name.startswith("distractors")] == ["distractors", "distractors:d1", "distractors:d2"]
    assert {name for name in arms if name.startswith("true+distractors")} == {
        "true+distractors", "true+distractors:d1", "true+distractors:d2"}
    assert len({arms[name]["key"] for name in arms if name.startswith("distractors")}) == 3

    runs = {"headers": [], "vaults": {}, "skips": {},
            "arms": {case.case_id: {"engine": "e", "arms": {
                "none": {"key": "none", "applied": [], "dropped": 0, "total": 1, "pool": "terms"},
                "distractors": {"key": "k0", "applied": [], "dropped": 0, "total": 1, "pool": "terms",
                                "draw": 0, "draw_terms": draw_zero},
                "distractors:d1": {"key": "k1", "applied": [], "dropped": 0, "total": 1, "pool": "terms",
                                   "draw": 1, "draw_terms": ["Candlelight Media", "Dunmore Group"]}}}},
            "decodes": {
                (case.case_id, "none"): {"record": "decode", "case_id": case.case_id, "key": "none", "status": "ok",
                                        "segments": [{"start": 0.0, "end": 1.0, "text": "we met alpha corp", "language": "en"}]},
                (case.case_id, "k0"): {"record": "decode", "case_id": case.case_id, "key": "k0", "status": "ok",
                                       "segments": [{"start": 0.0, "end": 1.0, "text": "we met alpha", "language": "en"}]},
                (case.case_id, "k1"): {"record": "decode", "case_id": case.case_id, "key": "k1", "status": "ok",
                                       "segments": [{"start": 0.0, "end": 1.0, "text": "we met alpha corp", "language": "en"}]}}}

    rows = hints_score.case_rows([case], runs)
    summary = hints_score.summarise(rows)["e"]["term"]["distractors"]

    # Draw 0 misses the only mention, draw 1 spells it right: the case averages to 0.5, and the spread shows.
    assert summary["term_error"]["k"] == 1 and summary["term_error"]["n"] == 2
    assert summary["term_error_vs_none"]["mean"] == pytest.approx(0.5)
    assert summary["draws"] == 2
    assert summary["seed_spread"]["term_error"] == {"mean": pytest.approx(1.0), "max": pytest.approx(1.0)}
    assert summary["term_error_vs_none"]["clustered"]["clusters"] == 1


def test_the_call_clustered_interval_widens_with_few_calls() -> None:
    # Two calls, three excerpts each. A case-level interval would treat six cases as independent; the clustered
    # one has one degree of freedom, so it must be wide. Mean 2; CR1 variance 2/1 * (3^2 + 3^2) / 6^2 = 1.
    pairs = [("call-a", 1.0), ("call-a", 1.0), ("call-a", 1.0), ("call-b", 3.0), ("call-b", 3.0), ("call-b", 3.0)]

    interval = hints_score.cluster_interval(pairs)

    assert interval["clusters"] == 2 and interval["n"] == 6
    assert interval["mean"] == pytest.approx(2.0)
    assert interval["lo"] == pytest.approx(2.0 - 12.706, abs=1e-3)
    assert interval["hi"] == pytest.approx(2.0 + 12.706, abs=1e-3)


def test_held_out_build_refuses_without_the_protocol_file(tmp_path: Path) -> None:
    heldout = tmp_path / "hints-heldout.json"
    heldout.write_text(json.dumps({"split": "heldout"}), encoding="utf-8")
    protocol = tmp_path / "protocol-hints-heldout.md"

    with pytest.raises(SystemExit, match="heldout-protocol"):
        hints.cmd_build(argparse.Namespace(recipes=str(heldout), out=str(tmp_path / "cases"), cache=str(tmp_path / "c"),
                                           fleurs_root=str(tmp_path / "f"), only=None, set="heldout",
                                           heldout_protocol=str(protocol)))
    with pytest.raises(SystemExit, match="heldout-protocol"):
        hints.load_recipes(heldout, "heldout", None)


def test_held_out_list_expands_from_the_dev_configuration(tmp_path: Path) -> None:
    (tmp_path / "hints-dev.json").write_text(json.dumps({
        "split": "dev", "distractors": {"seed": 5, "per_case": 3},
        "calls": {"d1": [0]}, "member_calls": {"m1": [1, 2]}, "pool_calls": ["p1"],
        "channels": {"seed": 9, "sizes": [1, 5, 20], "vault_pages": [100]},
        "language_cases": {"terms": {"min_characters": 7, "max_terms": 12}, "cases": [], "noise_cases": []}}),
        encoding="utf-8")
    (tmp_path / "recipes-heldout.json").write_text(json.dumps({"cases": [
        {"id": "ho-sustained-a-b", "category": "sustained",
         "parts": [{"type": "speech", "language": "aa"}, {"type": "speech", "language": "bb"}]},
        {"id": "ho-noise-only", "category": "noise", "parts": [{"type": "noise", "kind": "white"}]},
        {"id": "ho-noise-mid", "category": "noise",
         "parts": [{"type": "speech", "language": "aa"}, {"type": "noise", "kind": "pink"}]},
        {"id": "ho-mono", "category": "monolingual", "parts": [{"type": "speech", "language": "aa"}]},
    ]}), encoding="utf-8")
    protocol = tmp_path / "protocol-hints-heldout.md"
    protocol.write_text("frozen", encoding="utf-8")
    heldout = tmp_path / "hints-heldout.json"
    heldout.write_text(json.dumps({"name": "hints-heldout", "split": "heldout", "corpus": {},
                                   "labels": "hints-labels.json", "selection": {}, "calls": {"h1": [0, 2]}}),
                       encoding="utf-8")

    recipes = hints.load_recipes(heldout, "heldout", str(protocol))

    assert recipes["calls"] == {"h1": [0, 2]}
    assert recipes["member_calls"] == {"m1": [1, 2]}
    assert sorted(recipes["pool_calls"]) == ["d1", "p1"]
    assert recipes["distractors"] == {"seed": 5, "per_case": 3}
    assert recipes["channels"]["sizes"] == [1, 5, 20]
    cases = recipes["language_cases"]
    assert cases["recipes"] == "recipes-heldout.json"
    assert cases["terms"] == {"min_characters": 7, "max_terms": 12}
    assert cases["noise_cases"] == ["ho-noise-only"], "noise cases with speech are no hints case"
    assert [c["case"] for c in cases["cases"]] == ["ho-sustained-a-b"]
    assert cases["cases"][0]["terms_language"] == random.Random("5:ho-sustained-a-b").choice(["aa", "bb"])


def test_only_selects_a_kind_of_case(tmp_path: Path) -> None:
    term = term_case(tmp_path, "call-a", 0, "earlier", "we met alpha corp", ["Alpha Corp"])
    language = term_case(tmp_path, "call-b", 0, "earlier", "we met gamma works", ["Gamma Works"])
    language.truth["hints"]["kind"] = "language"

    chosen = hints.select_cases([term, language], ["kind:language"])

    assert [c.case_id for c in chosen] == [language.case_id]
    with pytest.raises(SystemExit, match="kind:noise"):
        hints.select_cases([term, language], ["kind:noise"])


def test_term_error_counts_only_mentions_and_other_error_leaves_them_out() -> None:
    reference = "call quillfeather labs about marta today".split()
    mentions = [{"term": "Quillfeather Labs", "first": 1, "stop": 3}, {"term": "Marta", "first": 4, "stop": 5}]

    outcome = hints_score.term_outcomes(reference, "call quill feather labs about martha today".split(), mentions)

    # The misspelling writes `quill` before the mention's first word — outside its span — so it counts.
    assert outcome == {"mentions": 2, "missed": 2, "other_words": 3, "other_edits": 0, "other_inserts": 1}


def test_an_inserted_word_inside_a_mention_is_no_ordinary_error_but_one_outside_is() -> None:
    reference = "call quillfeather labs about marta today".split()
    mentions = [{"term": "Quillfeather Labs", "first": 1, "stop": 3}, {"term": "Marta", "first": 4, "stop": 5}]

    outcome = hints_score.term_outcomes(
        reference, "call quillfeather anne labs about marta today anyway".split(), mentions)

    # `anne` lands between the mention's own words; `anyway` sits after the last reference word.
    assert outcome == {"mentions": 2, "missed": 0, "other_words": 3, "other_edits": 0, "other_inserts": 1}


def test_insertions_count_pool_terms_beyond_what_the_reference_speaks() -> None:
    reference = "we met quillfeather labs once".split()
    hypothesis = "we met quillfeather labs once quillfeather labs and marta".split()

    assert hints_score.insertions(reference, hypothesis, ["Quillfeather Labs", "Marta", "Unused Name"]) == 2


def test_net_cost_and_ordinary_error_pair_each_arm_against_none(tmp_path: Path) -> None:
    case_a = term_case(tmp_path, "call-a", 0, "earlier", "we met alpha corp today", ["Alpha Corp"])
    case_b = term_case(tmp_path, "call-b", 0, "earlier", "call beta labs now", ["Beta Labs"])

    def decode(case_id: str, key: str, text: str) -> dict:
        segment = {"start": 0.0, "end": 5.0, "text": text, "language": "en"}
        return {"record": "decode", "case_id": case_id, "key": key, "status": "ok", "segments": [segment],
                "windows": []}

    def plan(key: str) -> dict:
        return {"key": key, "applied": [], "dropped": 0, "total": 1, "pool": "terms"}

    runs = {"headers": [], "vaults": {}, "skips": {},
            "arms": {c.case_id: {"engine": "e", "arms": {"none": plan("none"), "true": plan("k1")}}
                     for c in (case_a, case_b)},
            "decodes": {
                (case_a.case_id, "none"): decode(case_a.case_id, "none", "we met alpha corporation today"),
                (case_a.case_id, "k1"): decode(case_a.case_id, "k1", "we met alpha corp today"),
                (case_b.case_id, "none"): decode(case_b.case_id, "none", "call beta labs now"),
                (case_b.case_id, "k1"): decode(case_b.case_id, "k1", "call the beta labs now")}}

    rows = hints_score.case_rows([case_a, case_b], runs)
    summary = hints_score.summarise(rows)["e"]["term"]["true"]

    # Case a fixes its name at no ordinary-word cost (-5); case b adds one inserted word (+1).
    assert summary["net_cost_vs_none"]["mean"] == pytest.approx(-2.0)
    assert summary["net_cost_vs_none"]["clustered"]["mean"] == pytest.approx(-2.0)
    # Case b's inserted word over its two outside-mention words is a 0.5 ordinary-error rate; case a's is 0.
    assert summary["ordinary_error_vs_none"]["mean"] == pytest.approx(0.25)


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
        terms = {"mentions": 2, "missed": 1, "other_words": 10, "other_edits": 1, "other_inserts": 0}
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
