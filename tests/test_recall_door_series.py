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


def test_candidate_calls_that_only_time_out_are_a_miss_not_unknown():
    # A timed-out call ends fast in the record; judged as `unknown`, a candidate that hangs would ship.
    count = MINIMUM + 40
    samples = recorded(service_latencies(count, seed=9), service_latencies(count, seed=10))
    for row in samples[1::12]:
        row.update(outcome="call-TimeoutError", elapsed_ms=1.0)
    verdict = series.judge(INSTRUMENT, "query_records", samples)
    assert verdict["verdict"] == series.MISSED
    assert verdict["candidate_failed"] == len(samples[1::12])


def test_a_failed_candidate_call_weighs_as_much_as_a_slow_one():
    count = MINIMUM + 40
    failed = recorded(service_latencies(count, seed=9), service_latencies(count, seed=10))
    slow = [dict(row) for row in failed]
    failed[1].update(outcome="call-ConnectionResetError", elapsed_ms=1.0)
    slow[1].update(elapsed_ms=10 ** 6)
    left, right = series.judge(INSTRUMENT, "read_page", failed), series.judge(INSTRUMENT, "read_page", slow)
    assert left["share_candidate_above_t_factor"] == right["share_candidate_above_t_factor"]
    assert left["verdict"] == right["verdict"]


def test_a_failed_reference_call_is_unknown_since_it_breaks_t():
    count = MINIMUM + 40
    samples = recorded(service_latencies(count, seed=9), service_latencies(count, seed=10))
    samples[0]["outcome"] = "call-TimeoutError"
    verdict = series.judge(INSTRUMENT, "query_records", samples)
    assert verdict["verdict"] == series.UNKNOWN
    assert verdict["reason"] == "reference-call-failed"


@pytest.mark.parametrize("change", [{"schema_version": 0}, {"verdict": "pass"}, {"door": None}])
def test_a_document_of_another_schema_reads_as_unknown_never_as_a_pass(change):
    document = series.verdict_document(INSTRUMENT, "read_page", {}, [], fault="worker-exited") | {"verdict": "met"}
    assert series.read_verdict(document)["verdict"] == series.MET
    assert series.read_verdict(document | change)["verdict"] == series.UNKNOWN


def test_a_local_run_exits_on_the_worst_door_it_judged():
    # Agents branch on the exit status; a missed door must not hide behind an unknown one, and no verdict is no pass.
    def documents(*verdicts):
        return [{"schema_version": series.SCHEMA_VERSION, "door": f"door-{index}", "verdict": verdict}
                for index, verdict in enumerate(verdicts)]

    assert series.exit_status(documents(series.MET, series.MET)) == series.EXIT_MET
    assert series.exit_status(documents(series.MET, series.UNKNOWN)) == series.EXIT_UNKNOWN
    assert series.exit_status(documents(series.UNKNOWN, series.MISSED)) == series.EXIT_MISSED
    assert series.exit_status([]) == series.EXIT_UNKNOWN
    assert series.exit_status([{"door": "read_page", "verdict": series.MET}]) == series.EXIT_UNKNOWN


class Service:
    """The MCP client of an arm, replaced at the socket: it answers each call with the next recorded reply."""

    def __init__(self, *replies: dict):
        self.replies, self.calls = list(replies), 0

    def call(self, name, arguments):
        self.calls += 1
        return 0.0, {"structuredContent": self.replies.pop(0)}


def refusal(code: str, retry: dict | None) -> dict:
    return {"success": False, "error": {"code": code, "message": "x", **({"retry": retry} if retry else {})}}


def test_a_setup_call_the_service_asks_to_resend_later_is_resent(tmp_path, monkeypatch):
    # Right after a start, a release may refuse a fixture write until it has warmed; without the resend every
    # nightly run against that release ends `unknown` before its first timed call.
    monkeypatch.setattr(series.time, "sleep", lambda seconds: None)
    arm = series.Arm("reference", tmp_path, Path(sys.executable), tmp_path / "arm", read_engine=None,
                     setup_patience=60)
    arm.client = Service(refusal("A_WARMING_CODE", {"tool": "manage_memory", "after_s": 10}), {"saved": True})
    assert arm.tool("manage_memory", {"operation": "files.create"}) == {"saved": True}
    assert arm.client.calls == 2


@pytest.mark.parametrize("retry", [None, {"tool": "manage_memory", "arguments": {"changed": True}, "after_s": 1},
                                   {"tool": "manage_memory", "after_s": 120}])
def test_a_setup_refusal_without_a_same_call_retry_inside_the_patience_stops_the_run(tmp_path, monkeypatch, retry):
    monkeypatch.setattr(series.time, "sleep", lambda seconds: None)
    arm = series.Arm("reference", tmp_path, Path(sys.executable), tmp_path / "arm", read_engine=None,
                     setup_patience=60)
    arm.client = Service(refusal("A_REFUSAL_CODE", retry), {"saved": True})
    with pytest.raises(series.MeasurementRefused):
        arm.tool("manage_memory", {"operation": "files.create"})
    assert arm.client.calls == 1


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
