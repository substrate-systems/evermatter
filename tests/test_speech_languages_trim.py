"""Tests for the trimmed build (`run.py build --trim`): the utterance trim and the join build check.

The speech filter is a stub over sample amplitude; no VAD model loads.
"""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "speech_languages"))

import run  # noqa: E402

RATE = run.SAMPLE_RATE


def _loud_stretches(samples: np.ndarray) -> list[dict]:
    """Stub speech filter: every stretch of non-zero samples is one speech piece."""
    voiced = np.abs(samples) > 1e-6
    edges = np.flatnonzero(np.diff(np.concatenate(([0], voiced.astype(int), [0]))))
    return [{"start": int(a), "end": int(b)} for a, b in zip(edges[::2], edges[1::2], strict=True)]


def _utterance(tmp_path: Path, name: str, lead: float, speech: float, tail: float, seed: int) -> run.Utterance:
    """A WAV of silence, a tone-like noise burst, silence; the burst is the utterance's speech."""
    rng = np.random.default_rng(seed)
    count = int(speech * RATE)
    body = rng.choice([-1.0, 1.0], count) * rng.uniform(0.05, 0.3, count)  # never a zero sample inside the speech
    samples = np.concatenate([np.zeros(int(lead * RATE)), body, np.zeros(int(tail * RATE))])
    folder = tmp_path / "audio" / "xx_yy" / "test"
    folder.mkdir(parents=True, exist_ok=True)
    run.write_wav(folder / name, np.round(samples * 32767).astype(np.int16))
    return run.Utterance(seed, name, "raw", "text", len(samples), "FEMALE")


def test_trimmed_case_keeps_only_each_utterances_speech_and_joins_without_a_gap(tmp_path):
    first = _utterance(tmp_path, "a.wav", lead=0.5, speech=2.0, tail=0.7, seed=1)
    second = _utterance(tmp_path, "b.wav", lead=0.3, speech=1.5, tail=0.4, seed=2)
    case = {"id": "c", "category": "sustained", "seed": 7, "gap_seconds": 0,
            "parts": [{"type": "speech", "config": "xx_yy", "split": "test", "language": "en", "utterances": 1},
                      {"type": "speech", "config": "xx_yy", "split": "test", "language": "hi", "utterances": 1}]}

    audio, truth = run.synthesize_case(case, [[first], [second]], tmp_path / "audio", trim=_loud_stretches)

    regions = truth["regions"]
    assert truth["trimmed"] is True
    assert [r["start"] for r in regions] == [0.0, 2.0]
    assert [r["end"] for r in regions] == [2.0, 3.5]
    assert regions[0]["trim"] == {"source_seconds": 3.2, "kept_from": 0.5, "kept_to": 2.5}
    assert len(audio) == int(3.5 * RATE)
    assert _loud_stretches(audio.astype(float)) == [{"start": 0, "end": int(3.5 * RATE)}]


def test_trimmed_build_keeps_an_utterance_whole_when_the_filter_hears_no_speech(tmp_path):
    silent = _utterance(tmp_path, "s.wav", lead=0.5, speech=1.0, tail=0.5, seed=3)
    case = {"id": "c", "category": "monolingual", "seed": 7, "gap_seconds": 0,
            "parts": [{"type": "speech", "config": "xx_yy", "split": "test", "language": "en", "utterances": 1}]}

    _samples, truth = run.synthesize_case(case, [[silent]], tmp_path / "audio", trim=lambda samples: [])

    assert truth["duration_seconds"] == pytest.approx(2.0, abs=0.01)


def _regions(*bounds_and_languages):
    return [{"kind": "speech", "start": a, "end": b, "language": lang} for a, b, lang in bounds_and_languages]


def test_join_check_counts_a_pause_within_the_radius_as_a_cut_and_a_farther_one_as_none():
    regions = _regions((0.0, 4.0, "en"), (4.0, 8.0, "hi"), (8.0, 12.0, "en"))
    # The filter pauses 4.15-4.3 s (0.15 s after the first join) and 8.25-8.4 s (0.25 s after the second).
    pieces = [{"start": 0, "end": int(4.15 * RATE)}, {"start": int(4.3 * RATE), "end": int(8.25 * RATE)},
              {"start": int(8.4 * RATE), "end": int(12.0 * RATE)}]

    joins = run.join_check(regions, pieces, 12.0)

    assert [(join["at"], join["cut"], join["switch"]) for join in joins] == [(4.0, True, True), (8.0, False, True)]


def test_join_check_counts_a_join_outside_every_speech_piece_as_a_cut():
    regions = _regions((0.0, 3.0, "en"), (3.0, 6.0, "en"))

    assert [join["cut"] for join in run.join_check(regions, [], 6.0)] == [True]
    assert [join["cut"] for join in run.join_check(regions, [{"start": 0, "end": int(2.5 * RATE)}], 6.0)] == [True]


def test_join_check_summary_fails_the_build_below_the_required_share():
    nineteen_of_twenty = {"a": [{"at": 1.0, "cut": False, "switch": True}] * 19, "b": [{"at": 2.0, "cut": True, "switch": False}]}
    eighteen_of_twenty = {"a": [{"at": 1.0, "cut": False, "switch": True}] * 18, "b": [{"at": 2.0, "cut": True, "switch": False}] * 2}

    passing = run.join_check_summary(nineteen_of_twenty, {})
    failing = run.join_check_summary(eighteen_of_twenty, {})

    assert (passing["share"], passing["passed"], passing["cut_joins"]) == (0.95, True, {"b": [2.0]})
    assert (failing["share"], failing["passed"]) == (0.9, False)
