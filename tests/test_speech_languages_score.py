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
