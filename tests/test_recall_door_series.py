"""The door series' verdict, judged from recorded samples, and the boundary of its harness.

The tail test is what refuses a release once a door is armed, so a wrong verdict either ships a
regression or blocks a good release. These tests feed `judge` the sample shape that `time_door`
records and check the three outcomes the spec names.
"""

from __future__ import annotations

import ast
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import recall_door_series as series  # noqa: E402

INSTRUMENT = series.load_instrument(ROOT)
MINIMUM = INSTRUMENT["series"]["minimum_samples"]


def recorded(reference: list[float], candidate: list[float]) -> list[dict]:
    """Samples as `time_door` records them, the arms alternating call by call."""
    rows = []
    for index, (left, right) in enumerate(zip(reference, candidate, strict=True)):
        rows.append({"arm": "reference", "index": index, "elapsed_ms": left, "outcome": "ok", "after_write": False})
        rows.append({"arm": "candidate", "index": index, "elapsed_ms": right, "outcome": "ok", "after_write": False})
    return rows


def service_latencies(count: int, seed: int) -> list[float]:
    """A served door's spread: most calls near 300 ms, a thin tail out to about a second."""
    rng = random.Random(seed)
    return [rng.lognormvariate(5.7, 0.35) for _ in range(count)]


def test_a_slow_runner_that_slows_both_arms_is_never_a_miss():
    # A runner three times slower stretches both arms; T moves with the reference, so the shares stay level.
    count = MINIMUM + 40
    reference = [value * 3 for value in service_latencies(count, seed=1)]
    candidate = [value * 3 for value in service_latencies(count, seed=2)]
    verdict = series.judge(INSTRUMENT, "recall_context", recorded(reference, candidate))
    assert verdict["verdict"] == series.MET


def test_a_tail_regression_on_a_few_calls_is_a_miss():
    # The candidate matches the reference on most calls, but one call in six takes four times as long.
    count = MINIMUM + 40
    reference = service_latencies(count, seed=3)
    candidate = [value * 4 if index % 6 == 0 else value
                 for index, value in enumerate(service_latencies(count, seed=4))]
    verdict = series.judge(INSTRUMENT, "search_memory", recorded(reference, candidate))
    assert verdict["verdict"] == series.MISSED
    # The document carries what the test used, so a refusal can be checked from it.
    test = verdict
    assert test["share_candidate_above_t_factor"] >= 2 * test["share_reference_above_t"]
    assert test["t_ms"] == series.nearest_rank(reference, 95)
    assert test["samples"] == {"reference": count, "candidate": count}
    assert test["p_value"] < 1 - INSTRUMENT["confidence"]


def test_a_median_shift_inside_the_factor_is_not_a_miss():
    # A candidate 5% slower on every call stays under T x 1.1 as often as the reference stays under T.
    count = MINIMUM + 40
    reference = service_latencies(count, seed=5)
    candidate = [value * 1.05 for value in service_latencies(count, seed=6)]
    assert series.judge(INSTRUMENT, "read_page", recorded(reference, candidate))["verdict"] == series.MET


def test_too_few_samples_is_unknown_even_when_the_candidate_is_far_slower():
    count = MINIMUM - 1
    reference = service_latencies(count, seed=7)
    candidate = [value * 10 for value in service_latencies(count, seed=8)]
    verdict = series.judge(INSTRUMENT, "bootstrap", recorded(reference, candidate))
    assert verdict["verdict"] == series.UNKNOWN
    assert verdict["reason"] == "too-few-samples"


def test_a_failed_call_makes_the_door_unknown_not_fast():
    # A refused call returns quickly; counting it as a sample would make a broken candidate look fast.
    count = MINIMUM + 40
    samples = recorded(service_latencies(count, seed=9), service_latencies(count, seed=10))
    samples[1]["outcome"] = "refused"
    verdict = series.judge(INSTRUMENT, "query_records", samples)
    assert verdict["verdict"] == series.UNKNOWN
    assert verdict["reason"] == "call-failed"


def test_a_failed_start_is_unknown_with_its_phase():
    document = series.verdict_document(INSTRUMENT, "hook_session", {}, [], fault="worker-exited",
                                       phase="worker-start")
    assert document["verdict"] == series.UNKNOWN
    assert document["fault_phase"] == "worker-start"


@pytest.mark.parametrize("door", sorted(INSTRUMENT["doors"]))
def test_every_contract_door_has_a_sample_count_that_meets_the_floor(door):
    # A door added to the contract without a profile count would time zero calls and stay unknown forever.
    assert INSTRUMENT["profile"]["samples"][door] >= MINIMUM


def test_the_instrument_reads_the_hook_budget_from_the_hook_script():
    # The armed tag fixes the hook's budget constant; losing the parse would record no budget at all.
    assert isinstance(INSTRUMENT["hook_budget_seconds"], float)


def _imports(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def test_the_harness_imports_nothing_from_evermatter():
    # An armed harness runs against later releases; an internal import would break it on a refactor.
    harness = _imports(ROOT / "scripts/recall_door_series.py")
    assert not harness & {"evermatter", "exomem"}
    assert not _imports(ROOT / "scripts/release_arm.py") & {"evermatter", "exomem"}
