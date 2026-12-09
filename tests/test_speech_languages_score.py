"""Tests for benchmarks/speech_languages/run.py's `score` over a small on-disk case build."""

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "speech_languages"))

import run  # noqa: E402


def write_build(directory: Path, truths: dict[str, tuple[str, dict]]) -> None:
    """A case directory as `build` leaves it: one silent WAV and one truth file per case, and the manifest."""
    directory.mkdir()
    cases = {}
    for case_id, (category, truth) in truths.items():
        run.write_wav(directory / f"{case_id}.wav", np.zeros(run.SAMPLE_RATE, dtype=np.int16))
        (directory / f"{case_id}.truth.json").write_text(json.dumps(truth), encoding="utf-8")
        cases[case_id] = {"category": category, "wav_sha256": run.sha256_file(directory / f"{case_id}.wav"),
                          "truth_sha256": run.sha256_file(directory / f"{case_id}.truth.json")}
    (directory / "manifest.json").write_text(json.dumps({"cases": cases}), encoding="utf-8")


def write_run(path: Path, arm: str, texts: dict[str, str]) -> None:
    lines = [{"record": "run", "arm": arm}]
    lines += [{"record": "case", "case_id": case_id, "status": "ok",
               "segments": [{"start": 0.0, "end": 1.0, "text": text, "language": "et"}]}
              for case_id, text in texts.items()]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def test_score_pairs_arms_over_more_than_twenty_cases(tmp_path):
    reference = "tere hommikust kõigile"
    truth = {"duration_seconds": 1.0, "regions": [
        {"kind": "speech", "language": "et", "config": "et_ee", "start": 0.0, "end": 1.0, "reference_text": reference}]}
    ids = [f"case-{n:02d}" for n in range(21)]
    write_build(tmp_path / "cases", {case_id: ("monolingual", truth) for case_id in ids})
    write_run(tmp_path / "a.jsonl", "A", dict.fromkeys(ids, reference))
    # Each case loses a different number of characters, so the paired differences spread.
    write_run(tmp_path / "b.jsonl", "B", {case_id: reference[: len(reference) - n] for n, case_id in enumerate(ids)})

    run.cmd_score(argparse.Namespace(cases=str(tmp_path / "cases"), runs=[str(tmp_path / "a.jsonl"), str(tmp_path / "b.jsonl")],
                                     out=str(tmp_path / "score.json"), pair=None, within=None, one_language=False))

    cer = json.loads((tmp_path / "score.json").read_text(encoding="utf-8"))["pairs"][0]["by_category"]["all"]["cer"]
    assert cer["n"] == 21
    assert cer["protocol_interval"]["method"] == "bootstrap"
    assert cer["protocol_interval"]["lo"] < cer["mean"] < cer["protocol_interval"]["hi"]


def speech(language: str, start: float, end: float, text: str) -> dict:
    return {"kind": "speech", "language": language, "config": language, "start": start, "end": end, "reference_text": text}


def test_within_keeps_cases_whose_every_speech_language_is_in_the_file(tmp_path):
    def case(case_id, *regions):
        truth = {"duration_seconds": 10.0, "regions": list(regions)}
        return run.Case(case_id, "any", tmp_path / f"{case_id}.wav", truth)

    cases = [
        case("estonian", speech("et", 0, 5, "tere")),
        case("estonian-english", speech("et", 0, 5, "tere"), speech("en", 5, 10, "hello")),
        case("estonian-hindi", speech("et", 0, 5, "tere"), speech("hi", 5, 10, "namaste")),
        case("noise-only", {"kind": "noise", "start": 0, "end": 10}),
    ]
    languages = tmp_path / "languages.json"
    languages.write_text(json.dumps({"languages": ["en", "et"]}), encoding="utf-8")

    within = run.within_languages(cases, languages, one_language=False)
    one_language = run.within_languages(cases, languages, one_language=True)

    assert [c.case_id for c in within] == ["estonian", "estonian-english"]
    assert [c.case_id for c in one_language] == ["estonian"]


def test_an_arm_without_language_labels_scores_no_language_metrics_not_zero():
    truth = {"duration_seconds": 10.0, "regions": [speech("et", 0, 5, "tere hommikust"), speech("en", 5, 10, "good morning")]}
    segments = [{"start": 0.0, "end": 5.0, "text": "tere hommikust"}, {"start": 5.0, "end": 10.0, "text": "good morning"}]
    unlabelled = {"language_labels": False, "segments": [{**s, "language": None} for s in segments]}
    labelled = {"segments": [{**segments[0], "language": "et"}, {**segments[1], "language": "et"}]}

    without = run.score_case(truth, unlabelled)["metrics"]
    with_labels = run.score_case(truth, labelled)["metrics"]

    assert without["cer"] == 0.0
    assert without["wrong_language_share"] is None
    assert without["switch_found_rate"] is None and without["switch_error_s"] is None
    assert with_labels["wrong_language_share"] == 0.5  # the English half is labelled Estonian
    assert with_labels["switch_found_rate"] == 0.0


def test_passage_cer_reads_only_the_regions_outside_the_host_language():
    host_first = {"duration_seconds": 12.0, "regions": [speech("et", 0, 4, "tere"), speech("en", 4, 6, "cat"),
                                                       speech("et", 6, 12, "head aega")]}
    record = {"segments": [{"start": 0.0, "end": 12.0, "text": "tere dog head aega", "language": "et"}]}
    one_language = {"duration_seconds": 4.0, "regions": [speech("et", 0, 4, "tere")]}

    metrics = run.score_case(host_first, record)["metrics"]

    assert metrics["passage_cer"] > metrics["cer"] > 0.0  # every edit sits in the English passage
    assert run.score_case(one_language, {"segments": [{"start": 0.0, "end": 4.0, "text": "tere", "language": "et"}]}
                          )["metrics"]["passage_cer"] is None
