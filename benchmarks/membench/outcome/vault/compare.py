"""Plan effect size and pair finished single-arm S and W draws from disk."""

from __future__ import annotations

import json
import math
import statistics

from ..stats import paired_interval
from . import report as vault_report
from . import run, suite
from .pages import BUILD_SUBJECT_PAGES

# Sensitivity inputs, not estimated spreads. Each is the SD of W-S across case-level draw means.
PAIRED_SD_SCENARIOS = (0.10, 0.20, 0.30)
# Every listed field fixes one condition that must match before attributing a difference to subject pages.
RUN_MATCH = (
    "product_revision",
    "exomem_version",
    "cli",
    "model",
    "effort",
    "prompt",
    "budget_usd",
    "total_budget_usd",
    "timeout",
    "billing",
    "input_digests",
    "digests",
    "selection",
    "decision_run",
    "comparison_draw",
    "worthwhile_effect",
)
REPORT_MATCH = ("judge", "bootstrap_seed", "model_reported")


def _finished(run_id: str, code: str) -> tuple[dict, dict, dict[str, dict]]:
    run_dir = run.run_dir_of(run.check_run_id(run_id))
    report_file = run_dir / "report.json"
    if not report_file.is_file():
        raise SystemExit(f"run {run_id} has no report.json; run report first")
    outcome = json.loads((run_dir / "outcome.json").read_text())
    if outcome.get("decision_run") is not False or not outcome.get("comparison_draw"):
        raise SystemExit(f"run {run_id} must be a development --comparison-draw")
    report = json.loads(report_file.read_text())
    arms = outcome.get("arms") or []
    if len(arms) != 1 or arms[0].get("code") != code:
        raise SystemExit(f"run {run_id} must be a single-arm {code} run")
    # A rolling alias can resolve differently between sessions of a single draw.
    reported = [row.get("model_reported") for row in report.get("cases") or []]
    if not reported or any(
        not isinstance(model, str) or not model.strip() or model != reported[0]
        for model in reported
    ):
        raise SystemExit(f"run {run_id} has unknown or inconsistent observed actors")
    report["model_reported"] = reported[0]
    if any(field not in outcome for field in RUN_MATCH) or any(
        field not in report for field in REPORT_MATCH
    ):
        raise SystemExit(
            f"run {run_id} lacks the settings needed to compare; repeat the run and report"
        )
    if report.get("digests") != outcome["digests"] or report.get("changed_since_run"):
        raise SystemExit(f"run {run_id} was reported against different case or input keys")
    if (
        report.get("incomplete")
        or report.get("run") != run_id
        or (report.get("product_revision") != outcome["product_revision"])
    ):
        raise SystemExit(f"run {run_id} has an incomplete or mismatched report")
    if report.get("worthwhile_effect") != outcome["worthwhile_effect"]:
        raise SystemExit(f"run {run_id} has a different worthwhile effect in its report")
    selection = outcome["selection"]
    selected = set(selection["selected"])
    served = {row["id"] for row in selection["served"]}
    expected = selected | served
    if selected & served or expected & {row["id"] for row in selection["excluded"]}:
        raise SystemExit(f"run {run_id} has overlapping case groups")
    rows = {}
    for row in report.get("cases") or []:
        case, score, contradicted = row["case"], row.get("score"), row.get("contradicted")
        if (
            row["arm"] != code
            or case in rows
            or type(score) not in (int, float)
            or not 0 <= score <= 1
            or type(contradicted) is not int
            or contradicted < 0
            or row.get("group") not in vault_report.GROUPS
            or (case in served) != (row.get("group") == suite.SERVED_GROUP)
        ):
            raise SystemExit(f"run {run_id} has a duplicate, wrong-arm or unscored case: {case}")
        rows[case] = row
    if set(rows) != expected or not rows:
        raise SystemExit(f"run {run_id} lacks a complete draw of the selected and served cases")
    return outcome, report, rows


def _side(run_ids: list[str], code: str) -> list[tuple[dict, dict, dict[str, dict]]]:
    if not run_ids or len(set(run_ids)) != len(run_ids):
        raise SystemExit("name distinct run ids for each draw")
    draws = [_finished(run_id, code) for run_id in run_ids]
    base_outcome, base_report, base_rows = draws[0]
    for outcome, report, rows in draws[1:]:
        _match(base_outcome, outcome, RUN_MATCH)
        _match(base_report, report, REPORT_MATCH)
        if outcome["arms"] != base_outcome["arms"]:
            raise SystemExit(f"arm {code} draws used different arm settings or frozen pages")
        if any(rows[case]["group"] != row["group"] for case, row in base_rows.items()):
            raise SystemExit(f"arm {code} draws recorded different case groups")
    return draws


def _match(a: dict, b: dict, keys: tuple[str, ...]) -> None:
    for key in keys:
        if a[key] != b[key]:
            raise SystemExit(f"the runs differ in {key}")


def _means(draws: list[tuple[dict, dict, dict[str, dict]]], field: str) -> dict[str, float]:
    return {
        case: statistics.mean(rows[case][field] for _, _, rows in draws) for case in draws[0][2]
    }


def mde(cases: int, draws: int, paired_sd: list[float] | None = None) -> str:
    if cases < 2 or not 1 <= draws <= 3:
        raise SystemExit("plan at least two cases and one to three draws")
    spreads = paired_sd if paired_sd is not None else PAIRED_SD_SCENARIOS
    if any(not math.isfinite(sd) or not 0 < sd <= 1 for sd in spreads):
        raise SystemExit(
            "each hypothetical paired case SD must be greater than zero and at most one"
        )
    lines = [
        f"Planning sensitivity for {cases} independent cases and {draws} draws per arm.",
        "Actual detectability is unknown without paired evidence.",
        f"A worthwhile gain is {run.WORTHWHILE_EFFECT:g} absolute share of key facts stated "
        f"({run.WORTHWHILE_EFFECT * 100:g} percentage points).",
        "Approximation uses 80% power, two-sided 5% significance, and SD across paired case means. "
        "Additional draws change the case means and do not increase the number of cases.",
        "",
        f"| Assumed paired case SD | Detectable difference | Cases to detect {run.WORTHWHILE_EFFECT:g} |",
        "|---|---|---|",
    ]
    lines.extend(
        f"| {sd:g} | {2.80 * sd / math.sqrt(cases):.4f} | "
        f"{max(2, math.ceil((2.80 * sd / run.WORTHWHILE_EFFECT) ** 2))} |"
        for sd in spreads
    )
    return "\n".join(lines)


def compare(a_ids: list[str], b_ids: list[str]) -> str:
    run.require_family_release()
    if not 1 <= len(a_ids) == len(b_ids) <= 3:
        raise SystemExit("name one to three complete draw pairs with equal numbers of S and W runs")
    if set(a_ids) & set(b_ids):
        raise SystemExit("each draw must have its own run id")
    side_a, side_b = _side(a_ids, "S"), _side(b_ids, "W")
    outcome_a, report_a, rows_a = side_a[0]
    outcome_b, report_b, rows_b = side_b[0]
    _match(outcome_a, outcome_b, RUN_MATCH)
    _match(report_a, report_b, REPORT_MATCH)
    if any(draw[0].get("product_dirty") is not False for draw in side_a + side_b):
        raise SystemExit("repeat the comparison runs on a clean product checkout")
    arm_a, arm_b = [outcome["arms"][0] for outcome in (outcome_a, outcome_b)]
    if (
        arm_b.get("build") != BUILD_SUBJECT_PAGES
        or arm_b.get("pages_digest") != outcome_b["comparison_draw"]
        or arm_a.get("build")
        or (
            {key: arm_a.get(key) for key in ("inputs", "env", "surface")}
            != {key: arm_b.get(key) for key in ("inputs", "env", "surface")}
        )
    ):
        raise SystemExit("use arm S and arm W with the same inputs, environment and surface")
    _directory, build = vault_report.checked_builds(outcome_b)["W"]
    if build.get("product_dirty") is not False:
        raise SystemExit("rebuild subject pages from the clean product checkout")

    if any(rows_b[case]["group"] != row["group"] for case, row in rows_a.items()):
        raise SystemExit("the two arms record different case groups")
    score_a, score_b = _means(side_a, "score"), _means(side_b, "score")
    harm_a, harm_b = _means(side_a, "contradicted"), _means(side_b, "contradicted")
    threshold = outcome_b["worthwhile_effect"]
    lines = [
        "Vault development comparison — instrument evidence",
        f"{len(a_ids)} draws per arm. A worthwhile gain is {threshold:g} absolute share of key facts stated.",
        "",
        "| case group | paired cases | W-S key fact share (95% interval) | "
        "W-S contradicted facts per case (95% interval) |",
        "|---|---|---|---|",
    ]
    seed = report_a["bootstrap_seed"]
    headline = None
    for group in vault_report.GROUPS:
        cases = sorted(case for case, row in rows_a.items() if row["group"] == group)
        score = paired_interval([score_b[c] - score_a[c] for c in cases], seed=seed, unit="case")
        harm = paired_interval([harm_b[c] - harm_a[c] for c in cases], seed=seed, unit="case")
        if group == vault_report.HEADLINE:
            headline = score["ci95"]
        lines.append(
            f"| {group} | {len(cases)} | {vault_report._interval(score)} | {vault_report._interval(harm)} |"
        )
    if headline is None or headline[0] <= 0:
        lines += ["", "Headline gain not shown."]
        if headline is None or headline[1] >= 0:
            lines.append("The headline interval is inconclusive.")
    elif headline[0] < threshold:
        lines += ["", "The headline shows a gain. A worthwhile gain is unverified."]
    else:
        lines += ["", "The headline interval shows a worthwhile gain."]
    lines += [
        "",
        "| case | group | S score | W score | W-S score | S contradicted | W contradicted | W-S contradicted |",
        "|---|---|---|---|---|---|---|---|",
    ]
    lines.extend(
        f"| {case} | {rows_a[case]['group']} | {score_a[case]:.4f} | {score_b[case]:.4f} | "
        f"{score_b[case] - score_a[case]:.4f} | {harm_a[case]:.4f} | {harm_b[case]:.4f} | "
        f"{harm_b[case] - harm_a[case]:.4f} |"
        for case in sorted(rows_a)
    )
    return "\n".join(lines)
