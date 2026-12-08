"""Post-hoc pairing of finished single-arm vault-suite runs.

A run is one draw of its arm. ``compare`` pairs case means across two sides and ``mde`` states the effect
a planned pairing can detect, both from reports already on disk; neither command starts a model.
"""

from __future__ import annotations

import json
import math
import statistics
from pathlib import Path

from ..stats import paired_interval
from . import report as vault_report
from .run import check_run_id, run_dir_of

ASSUMPTION = (
    "sd_paired assumed √2 × the baseline's per-case score SD: "
    "arms independent per case with equal spread"
)


def _report(run_id: str) -> tuple[Path, dict, dict]:
    run_dir = run_dir_of(check_run_id(run_id))
    report_file = run_dir / "report.json"
    if not report_file.is_file():
        raise SystemExit(f"run {run_id} has no report.json; run report first")
    outcome = json.loads((run_dir / "outcome.json").read_text())
    arms = outcome.get("arms") or []
    if len(arms) != 1:
        raise SystemExit(f"run {run_id} holds {len(arms)} arms; only single-arm runs can be paired")
    return run_dir, outcome, json.loads(report_file.read_text())


def _scored(report: dict) -> list[dict]:
    return [row for row in report.get("cases", []) if row.get("score") is not None]


def _worthwhile(report: dict, outcome: dict) -> float:
    return report.get("worthwhile_effect", outcome.get("worthwhile_effect", 0.10))


def mde_value(scores: list[float], cases: int, draws: int) -> float:
    if len(scores) < 2:
        raise SystemExit("the baseline has fewer than 2 scored per-case values")
    sd = statistics.stdev(scores)
    return 2.80 * math.sqrt(2) * sd / math.sqrt(cases * draws)


def mde(baselines: list[str], cases: int, draws: int) -> str:
    rows = []
    worthwhile = []
    for run_id in baselines:
        _run_dir, outcome, report = _report(run_id)
        rows.extend(_scored(report))
        worthwhile.append(_worthwhile(report, outcome))
    if len(set(worthwhile)) != 1:
        raise SystemExit("the baseline runs record different worthwhile effects")
    value = mde_value([row["score"] for row in rows], cases, draws)
    return "\n".join(
        [
            f"minimum detectable effect: {round(value, 4)} share of key facts",
            f"assumption: {ASSUMPTION}",
            f"smallest worthwhile effect: {worthwhile[0]:g}",
        ]
    )


def _input_identity(outcome: dict) -> dict:
    return {
        name: {key: value for key, value in entry.items() if key != "embedding_seed"}
        for name, entry in (outcome.get("input_digests") or {}).items()
    }


def _validate_side(run_ids: list[str]) -> list[tuple[Path, dict, dict]]:
    side = [_report(run_id) for run_id in run_ids]
    first = side[0]
    for _run_dir, outcome, _report_data in side[1:]:
        if _input_identity(outcome) != _input_identity(first[1]):
            raise SystemExit("the runs on one side do not share the same frozen input digests")
        if outcome.get("product_revision") != first[1].get("product_revision"):
            raise SystemExit("the runs on one side do not share the same product revision")
        selected = outcome.get("selection", {}).get("selected")
        if selected != first[1].get("selection", {}).get("selected"):
            raise SystemExit("the runs on one side do not share the same selected case ids")
    return side


def _case_means(side: list[tuple[Path, dict, dict]]) -> dict[str, dict]:
    draws = {}
    for _run_dir, _outcome, report in side:
        for row in _scored(report):
            draws.setdefault(row["case"], []).append(row["score"])
    return {
        case: {"mean": round(statistics.mean(values), 4), "draws": len(values), "scores": values}
        for case, values in draws.items()
    }


def compare(a_ids: list[str], b_ids: list[str]) -> str:
    side_a = _validate_side(a_ids)
    side_b = _validate_side(b_ids)
    outcome_a, outcome_b = side_a[0][1], side_b[0][1]
    if _input_identity(outcome_a) != _input_identity(outcome_b):
        raise SystemExit("the two sides do not share the same frozen input digests")
    if outcome_a.get("product_revision") != outcome_b.get("product_revision"):
        raise SystemExit("the two sides do not share the same product revision")
    if outcome_a.get("selection", {}).get("selected") != outcome_b.get("selection", {}).get(
        "selected"
    ):
        raise SystemExit("the two sides do not share the same selected case ids")

    a = _case_means(side_a)
    b = _case_means(side_b)
    paired_cases = sorted(set(a) & set(b))
    diffs = [b[case]["mean"] - a[case]["mean"] for case in paired_cases]
    interval = paired_interval(diffs, seed=vault_report.SEED, unit="case")
    flat_a = [score for row in a.values() for score in row["scores"]]
    if len(flat_a) < 2:
        raise SystemExit("side A has fewer than 2 scored per-case values")
    sd = statistics.stdev(flat_a)
    draws = min(len(a_ids), len(b_ids))
    detectable = 2.80 * math.sqrt(2) * sd / math.sqrt(max(len(paired_cases), 1) * draws)
    worthwhile = _worthwhile(side_b[0][2], outcome_b)
    lines = [
        "instrument evidence, not a decision run",
        f"paired minimum detectable effect: {round(detectable, 4)} share of key facts "
        f"for {len(paired_cases)} paired cases and {draws} draws per side; {ASSUMPTION}; "
        f"smallest worthwhile effect: {worthwhile:g}",
        "",
        "| case | A mean | B mean | B-A | draws A | draws B |",
        "|---|---|---|---|---|---|",
    ]
    for case in paired_cases:
        lines.append(
            f"| {case} | {a[case]['mean']} | {b[case]['mean']} | "
            f"{round(b[case]['mean'] - a[case]['mean'], 4)} | {a[case]['draws']} | {b[case]['draws']} |"
        )
    lines += [
        "",
        f"paired mean difference: {interval['mean_difference']}, 95% interval {interval['ci95']} "
        f"over {interval['paired_cases']} paired cases",
    ]
    if (
        interval["mean_difference"] is None
        or interval["ci95"] is None
        or interval["ci95"][0] <= 0 <= interval["ci95"][1]
    ):
        lines.append("an effect is not shown")
    return "\n".join(lines)
