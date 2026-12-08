"""The vault suite's report: the share of key facts each arm's answers state, what it cost, and how far to trust it.

A case scores the fraction of its key facts that the answer states. An unanswered session scores 0. A case
whose key is ambiguous is undecided, and a session the harness failed to run, or whose judgement failed, is
unknown: neither is scored. Each arm's mean comes with a percentile bootstrap 95% interval over cases.

Cases fall in groups by how many decisive references their answer needs; the headline is the group that
needs two or more, where following links and combining facts can matter. A case whose every decisive
reference an earlier capture served is its own group, played only by a comparative run. Two arms compare by
the paired per-case difference in score and in contradicted facts, as description only: no family is
released for this suite, so the report draws no comparative verdict. The report is incomplete when the
judge's two passes agree on fewer than ``AGREEMENT_FLOOR`` of the facts graded twice, or when a judgement
failed.
"""

from __future__ import annotations

import itertools
import json
import math
import statistics
from pathlib import Path

from recall_parity.scoring import percentile_bootstrap_ci

from .. import billing, gate, workspace
from ..epistemic.report import AGREEMENT_FLOOR
from ..judging import JUDGE_FAMILY
from ..stats import MIN_UNITS, paired_interval
from . import judge, session_files, suite

SEED = judge.SEED
#: Every actor session runs through the Claude CLI (``run.play``), so the actor is always of Claude's family.
ACTOR_FAMILY = "claude"
HEADLINE = "2 or more decisive references"
#: The report's groups in the order it prints them: the headline, the one-reference cases, then the served group.
GROUPS = (HEADLINE, "1 decisive reference", suite.SERVED_GROUP)


def group_of(case: dict, served: set[str]) -> str:
    if case["id"] in served:
        return suite.SERVED_GROUP
    return HEADLINE if len(case["decisive_refs"]) >= 2 else GROUPS[1]


def case_row(session: dict, case: dict, verdict: dict | None) -> dict:
    row = {
        "case": case["id"],
        "arm": session["arm"],
        "facts": len(case["answer_facts"]),
        "stated": None,
        "contradicted": None,
        "score": None,
        "tool_calls": session["tool_calls"],
        "tokens": session["tokens"],
        "cost_usd": session["cost_usd"],
        "seconds": session["seconds"],
        "wall_seconds": session.get("wall_seconds"),
        "budget_stop": session["budget_stop"],
    }
    if case["ambiguous"]:
        return {**row, "state": "undecided: the key is ambiguous"}
    if session["status"] == "unknown":
        return {**row, "state": "unknown: " + "; ".join(session["log"]["harness_faults"])[:300]}
    if session["status"] == "unanswered":
        return {**row, "state": "unanswered", "stated": 0, "contradicted": 0, "score": 0.0}
    if verdict is None:
        return {**row, "state": "unknown: no verdict"}
    stated = sum(f["verdict"] == "stated" for f in verdict["facts"])
    contradicted = sum(f["verdict"] == "contradicted" for f in verdict["facts"])
    return {
        **row,
        "state": "judged",
        "stated": stated,
        "contradicted": contradicted,
        "score": round(stated / row["facts"], 4),
    }


def _mean_with_interval(values: list[float]) -> tuple[float | None, list[float] | None]:
    interval = percentile_bootstrap_ci(values, seed=SEED) if len(values) >= MIN_UNITS else None
    mean = round(statistics.mean(values), 4) if values else None
    return mean, [round(v, 4) for v in interval] if interval else None


def scored(rows: list[dict]) -> dict:
    """A group's mean share of key facts stated and its contradicted facts per case, over its scored cases."""
    decided = [row for row in rows if row["score"] is not None]
    share, share_ci = _mean_with_interval([row["score"] for row in decided])
    harm, harm_ci = _mean_with_interval([row["contradicted"] for row in decided])
    return {
        "cases_scored": len(decided),
        "mean_fact_share": share,
        "ci95": share_ci,
        "contradicted_per_case": harm,
        "contradicted_ci95": harm_ci,
    }


def paired(rows: list[dict], base: str, other: str, field: str) -> dict:
    """The paired per-case difference ``other - base`` in ``field``, without a verdict: description only."""
    a = {r["case"]: r[field] for r in rows if r["arm"] == base and r[field] is not None}
    b = {r["case"]: r[field] for r in rows if r["arm"] == other and r[field] is not None}
    common = sorted(set(a) & set(b))
    found = paired_interval([b[c] - a[c] for c in common], seed=SEED, unit="case")
    return {k: v for k, v in found.items() if k != "verdict"}


def minimum_detectable_effect(rows: list[dict], base: str, other: str, selected: int) -> dict:
    """The independent-arms mean-difference bound one paired case and draw can detect.

    ``n`` is the number of cases scored on both arms; before any case is scored on both it is the
    number selected, marked as such. ``k`` is the observed number of sessions per case and arm, one
    in the current runner.
    """
    a = {row["case"] for row in rows if row["arm"] == base and row["score"] is not None}
    b = {row["case"] for row in rows if row["arm"] == other and row["score"] is not None}
    common = sorted(a & b)
    counts: dict[tuple[str, str], int] = {}
    for row in rows:
        if row["score"] is not None:
            key = (row["case"], row["arm"])
            counts[key] = counts.get(key, 0) + 1
    if common:
        n = len(common)
        basis = "scored"
        draws = min(min(counts[(case, base)], counts[(case, other)]) for case in common)
    else:
        n = selected
        basis = "selected"
        positive = [count for count in counts.values() if count]
        draws = min(positive) if positive else 1
    value = 2.80 * math.sqrt(0.5**2 + 0.5**2) / math.sqrt(n * draws)
    return {
        "mde": round(value, 4),
        "paired_cases": n,
        "draws_per_case_arm": draws,
        "cases": basis,
    }


def case_pairs(rows: list[dict], base: str, other: str) -> list[dict]:
    """The per-case score rows of one arm pair."""
    a = {row["case"]: row for row in rows if row["arm"] == base}
    b = {row["case"]: row for row in rows if row["arm"] == other}
    out = []
    for case in sorted(set(a) & set(b)):
        left, right = a[case], b[case]
        difference = (
            round(right["score"] - left["score"], 4)
            if left["score"] is not None and right["score"] is not None
            else None
        )
        out.append(
            {
                "case": case,
                "group": left["group"],
                "base_score": left["score"],
                "other_score": right["score"],
                "difference": difference,
            }
        )
    return out


def costs(sessions: list[dict], interrupted: int, cap_usd: float) -> dict:
    """The sessions' totals; ``interrupted`` sessions left no record, so each counts at ``cap_usd`` and the sums are partial."""
    tokens: dict[str, int] = {}
    for session in sessions:
        for kind, count in (session["tokens"] or {}).items():
            tokens[kind] = tokens.get(kind, 0) + count
    without_result = sum(1 for s in sessions if not s["log"]["results"])
    return {
        "sessions": len(sessions) + interrupted,
        # What the launcher reported for the sessions, billed to API credits, and the cap of each interrupted one.
        "cost_usd": round(sum(s["cost_usd"] for s in sessions) + interrupted * cap_usd, 4),
        "tokens": tokens,
        "seconds": round(sum(s["seconds"] for s in sessions), 1),
        "sessions_without_result": without_result,
        "interrupted_sessions": interrupted,
        "partial": without_result > 0 or interrupted > 0,
    }


def servings(run_dir: Path) -> dict[str, list[dict]]:
    """Each arm's server starts: their timings, the recall states each settled with, the files each
    start changed, and any fault."""
    out = {}
    for path in sorted(run_dir.glob("arms/*/serving.jsonl")):
        out[path.parent.name] = [
            {
                "start_seconds": call.get("start_seconds"),
                "warm_seconds": call.get("warm_seconds"),
                "search_warm_seconds": call.get("search_warm_seconds"),
                "recall_settle_seconds": call.get("recall_settle_seconds"),
                "recall_states": call.get("recall_states"),
                "start_changed_files": len(call.get("start_changed") or []),
                "fault": call.get("fault"),
            }
            for call in map(json.loads, path.read_text().splitlines())
        ]
    return out


def pages_build_record(outcome: dict, arm: dict) -> dict | None:
    """The checked pages build an arm prepared from, when its outcome record carries the digest."""
    digest = arm.get("pages_digest")
    if not digest:
        return None
    record_file = workspace.RUN_ROOT / "pages" / digest / "build.json"
    if not record_file.is_file():
        return None
    return json.loads(record_file.read_text())


def build_rows(run_dir: Path, outcome: dict) -> list[dict]:
    """The one-off subject-page build evidence of each built arm, from the frozen input it used."""
    rows = []
    for arm in outcome["arms"]:
        name = arm.get("build")
        if not name:
            continue
        record = pages_build_record(outcome, arm)
        if record is None:
            continue
        sessions = record.get("sessions") or []
        cost = sum(
            session.get("cost_usd")
            if isinstance(session.get("cost_usd"), (int, float))
            else session.get("budget_usd", 0)
            for session in sessions
        )
        rows.append(
            {
                "arm": arm["code"],
                "build": name,
                "digest": arm.get("pages_digest"),
                "status": "finished",
                "subjects": len(record.get("subjects") or []),
                "pages": len(record.get("pages") or []),
                "removals": len(record.get("removals") or []),
                "existing_changed": len(record.get("existing_changed") or []),
                "page_type": record.get("page_type"),
                "sessions": len(sessions),
                "cost_usd": round(cost, 4),
            }
        )
    return rows


def build(run_dir: Path, cases: dict[str, dict]) -> dict:
    outcome = json.loads((run_dir / "outcome.json").read_text())
    found = session_files.read(run_dir)
    sessions, attempts = found.current, found.earlier
    unblinding_file = run_dir / "unblinding.json"
    unblinding = json.loads(unblinding_file.read_text()) if unblinding_file.exists() else {}
    first = judge.verdicts_of(run_dir / "judge" / "verdicts.jsonl")
    verdict_of = {(u["case"], u["arm"]): first.get(item) for item, u in unblinding.items()}
    served = {row["id"] for row in outcome["selection"].get("served", [])}
    rows = []
    for session in sessions:
        case = cases[session["case"]]
        row = case_row(session, case, verdict_of.get((session["case"], session["arm"])))
        rows.append({**row, "group": group_of(case, served)})
    arm_codes = [arm["code"] for arm in outcome["arms"]]
    ablations = {arm["code"] for arm in outcome["arms"] if arm.get("ablation")}
    comparative = len(arm_codes) > 1
    playable = set(outcome["selection"]["selected"]) | (served if comparative else set())
    per_arm = {}
    for arm in arm_codes:
        mine = [row for row in rows if row["arm"] == arm]
        per_arm[arm] = {
            "ablation": arm in ablations,
            "groups": {
                group: scored([r for r in mine if r["group"] == group])
                for group in GROUPS
                if any(r["group"] == group for r in mine)
            },
            "contradicted_facts": sum(row["contradicted"] or 0 for row in mine),
            "unanswered": sum(row["state"] == "unanswered" for row in mine),
            "budget_stops": sum(row["budget_stop"] for row in mine),
            "unknown": sum(row["state"].startswith("unknown") for row in mine),
            "undecided": sum(row["state"].startswith("undecided") for row in mine),
            "never_played": sorted(playable - {row["case"] for row in mine}),
            # Cases whose link graph differed from the one the server settled with: not all cases saw one graph.
            "graph_moved": sorted(
                s["case"] for s in sessions if s["arm"] == arm and s.get("graph_moved")
            ),
        }
    pairs = {}
    for base, other in itertools.combinations(arm_codes, 2):
        for group in GROUPS:
            in_group = [r for r in rows if r["group"] == group]
            if in_group:
                pairs[f"{other}-{base}: {group}"] = {
                    "score": paired(in_group, base, other, "score"),
                    "contradicted_facts": paired(in_group, base, other, "contradicted"),
                }
    mde = {}
    build_case_pairs = {}
    outcome_arms = {arm["code"]: arm for arm in outcome["arms"]}
    for base, other in itertools.combinations(arm_codes, 2):
        if outcome_arms[other].get("build"):
            key = f"{other}-{base}"
            mde[key] = minimum_detectable_effect(
                rows, base, other, len(outcome["selection"]["selected"])
            )
            build_case_pairs[key] = case_pairs(rows, base, other)
    agreement = judge.agreement(run_dir)
    failed = judge.failed(run_dir)
    incomplete = []
    if agreement["rate"] is None:
        incomplete.append("incomplete: no fact was judged twice")
    elif agreement["rate"] < AGREEMENT_FLOOR:
        incomplete.append(
            f"incomplete: judge agreement {agreement['rate']:.2f} is below {AGREEMENT_FLOOR}"
        )
    if failed:
        incomplete.append(f"incomplete: {len(failed)} judgements failed")
    judge_file = run_dir / "judge" / "judge.json"
    judged_by = json.loads(judge_file.read_text()) if judge_file.exists() else None
    cap = outcome["budget_usd"]
    current = costs(sessions, found.interrupted, cap)
    replaced = costs(attempts, found.interrupted_earlier, cap)
    walls = [s["wall_seconds"] for s in sessions if s.get("wall_seconds") is not None]
    builds = build_rows(run_dir, outcome)
    build_cost = round(sum(row["cost_usd"] for row in builds), 4)
    return {
        "label": gate.LABEL,
        # No family is released for this suite, so no run of it is decision evidence.
        "evidence": "instrument",
        "run": run_dir.name,
        "product_revision": outcome["product_revision"],
        "model": outcome["model"],
        "effort": outcome["effort"],
        "budget_usd_per_session": outcome["budget_usd"],
        "billing_transport": outcome["billing"].get("transport"),
        "billing": billing.line(
            outcome["billing"]["actor"],
            sorted({s["observed"]["billing"] for s in sessions + attempts}),
        ),
        "actor_family": ACTOR_FAMILY,
        "judge": judged_by,
        "judge_family": JUDGE_FAMILY[judged_by["backend"]] if judged_by else None,
        "judge_agreement": agreement,
        "judge_cost_usd_notional": judge.judge_cost_usd(run_dir),
        "incomplete": incomplete,
        # Sessions from before the graph signature was recorded: unknown, never counted as unmoved.
        "graph_unrecorded": sum("graph_moved" not in s for s in sessions),
        "headline": HEADLINE,
        "arms": per_arm,
        "pairs": pairs,
        "mde": mde,
        "build_case_pairs": build_case_pairs,
        "builds": builds,
        "servings": servings(run_dir),
        "cost": {
            **current,
            # Earlier attempts of replayed cases: paid for, so they count in the run's total.
            "replaced_attempts": replaced,
            "build_sessions": sum(row["sessions"] for row in builds),
            # A pages build is a reusable input: its one-off cost is evidence beside the run, never part of the run total.
            "one_off_build_cost_usd": build_cost,
            "total_cost_usd": round(current["cost_usd"] + replaced["cost_usd"], 4),
            "total_partial": current["partial"] or replaced["partial"],
            "wall_seconds_per_case": round(statistics.mean(walls), 1) if walls else None,
        },
        "selection": outcome["selection"],
        "cases": rows,
    }


def _interval(pair: dict) -> str:
    if pair["mean_difference"] is None:
        return f"needs {MIN_UNITS} paired cases, has {pair['paired_cases']}"
    return f"mean difference {pair['mean_difference']}, 95% interval {pair['ci95']}"


def _cost_source(report: dict) -> str:
    """Who reported the cost figure, and whether it was billed."""
    if report.get("billing_transport") == "cli":
        return "notional on the subscription, as the CLI reported"
    return "on API credits as the launcher reported"


def _partial_note(totals: dict, cap_usd: float) -> str:
    notes = []
    if totals["sessions_without_result"]:
        notes.append(f"{totals['sessions_without_result']} sessions reported no usage")
    if totals["interrupted_sessions"]:
        notes.append(
            f"{totals['interrupted_sessions']} interrupted sessions left no record "
            f"and count at their ${cap_usd:g} cap"
        )
    return f"; {' and '.join(notes)}, so these sums are partial" if notes else ""


def _settle_say(call: dict) -> str:
    """The recall settle's part of a server-start line: its seconds and the states it settled with.

    Calls recorded before the settle wait keep neither field, so the line keeps their earlier shape.
    """
    settle = call.get("recall_settle_seconds")
    if settle is None:
        return ""
    states = ", ".join(
        f"{name} {state}"
        for name, state in (call.get("recall_states") or {}).items()
        if state is not None
    )
    return f", then recall blocks {settle} s" + (f" as {states}" if states else "")


def _graph_notes(report: dict) -> list[str]:
    notes = [
        f"Arm {arm}: the link graph changed after the server settled for {len(a['graph_moved'])} cases "
        f"({', '.join(a['graph_moved'])}), so its cases did not all see the same graph."
        for arm, a in report["arms"].items()
        if a["graph_moved"]
    ]
    if report["graph_unrecorded"]:
        notes.append(f"{report['graph_unrecorded']} sessions recorded no link graph signature.")
    return notes


def markdown(report: dict) -> str:
    cost = report["cost"]
    judged = report["judge"]
    lines = [
        f"# Vault suite run {report['run']}",
        "",
        f"An {report['label']}: {report['evidence']} evidence, which supports no comparative claim.",
        "",
        f"Product {report['product_revision'][:12]}, agent {report['model']} at {report['effort']} effort, "
        f"budget cap ${report['budget_usd_per_session']:g} per session.",
        report["billing"],
        "Judge: "
        + (
            f"{judged['model']} on {judged['backend']} ({judged.get('billing', 'unknown')}), "
            f"{report['judge_family']} (the actor is {report['actor_family']}); "
            if judged
            else "not run; "
        )
        + f"agreement on facts judged twice: {report['judge_agreement']['agree']}/{report['judge_agreement']['facts']}.",
        *report["incomplete"],
        *_graph_notes(report),
        "",
        f"Headline: the {report['headline']} group.",
    ]
    for name, entry in report.get("mde", {}).items():
        cases = (
            f"{entry['paired_cases']} paired cases"
            if entry["cases"] == "scored"
            else f"{entry['paired_cases']} paired cases (the number selected; no case is scored on both arms yet)"
        )
        lines.append(
            f"Minimum detectable effect for {name}: {entry['mde']} share of key facts, for {cases} "
            f"and {entry['draws_per_case_arm']} draws per case and arm (two-sided 5% test, 80% power, "
            "assuming per-arm score SD at its 0.5 bound and independent arms)."
        )
    for row in report.get("builds", []):
        lines.append(
            f"Build for arm {row['arm']} ({row['build']}, {row['status']}): "
            f"{row['subjects']} subjects chosen, {row['pages']} pages written, "
            f"{row['removals']} removed over cap, "
            f"{row['existing_changed']} existing notes changed, page type {row['page_type']!r}; "
            f"{row['sessions']} build sessions cost ${row['cost_usd']} once, outside this run's total."
        )
    lines += [
        "",
        "| arm | group | cases scored | mean share of key facts stated | 95% interval "
        "| contradicted facts per case | 95% interval |",
        "|---|---|---|---|---|---|---|",
    ]
    for arm, a in report["arms"].items():
        label = f"{arm} (ablation)" if a["ablation"] else arm
        for group, g in a["groups"].items():
            short = f"needs {MIN_UNITS} cases"
            lines.append(
                f"| {label} | {group} | {g['cases_scored']} | {g['mean_fact_share']} | "
                f"{g['ci95'] or short} | {g['contradicted_per_case']} | {g['contradicted_ci95'] or short} |"
            )
    lines += [
        "",
        "| arm | contradicted facts | unanswered | budget stops | unknown | undecided | selected, never played |",
        "|---|---|---|---|---|---|---|",
    ]
    for arm, a in report["arms"].items():
        lines.append(
            f"| {arm} | {a['contradicted_facts']} | {a['unanswered']} | {a['budget_stops']} | "
            f"{a['unknown']} | {a['undecided']} | {len(a['never_played'])} |"
        )

    def effect_say(pair: dict) -> str:
        interval = pair.get("ci95")
        if (
            pair.get("mean_difference") is None
            or interval is None
            or interval[0] <= 0 <= interval[1]
        ):
            return "; an effect is not shown"
        return ""

    for name, pair in report["pairs"].items():
        lines.append(
            f"\n{name}, description only: score {_interval(pair['score'])}"
            f"{effect_say(pair['score'])}; "
            f"contradicted facts {_interval(pair['contradicted_facts'])}"
            f"{effect_say(pair['contradicted_facts'])}."
        )
    for name, rows in report.get("build_case_pairs", {}).items():
        base, other = name.rsplit("-", 1)[1], name.rsplit("-", 1)[0]
        lines += [
            "",
            f"| case | group | {base} score | {other} score | {other}-{base} |",
            "|---|---|---|---|---|",
        ]
        for row in rows:
            lines.append(
                f"| {row['case']} | {row['group']} | {row['base_score']} | {row['other_score']} | {row['difference']} |"
            )
    replaced = cost["replaced_attempts"]
    cap = report["budget_usd_per_session"]
    lines += [
        "",
        f"Cost: {cost['sessions']} sessions, ${cost['cost_usd']} {_cost_source(report)}, "
        f"{cost['seconds']} s of session time, tokens {json.dumps(cost['tokens'])}"
        + _partial_note(cost, cap)
        + ".",
        f"Replaced attempts: {replaced['sessions']} sessions, ${replaced['cost_usd']}"
        + _partial_note(replaced, cap)
        + f". Run total ${cost['total_cost_usd']}"
        + (", partial." if cost["total_partial"] else "."),
        *(
            [
                f"One-off pages build cost beside this run: ${cost['one_off_build_cost_usd']} "
                f"from {cost['build_sessions']} build sessions; not added to the run total."
            ]
            if cost.get("build_sessions")
            else []
        ),
        f"Wall time per case on a settled server: {cost['wall_seconds_per_case']} s on average.",
    ]
    for arm, calls in report["servings"].items():
        for n, call in enumerate(calls, 1):
            lines.append(
                f"Arm {arm} server start {n}: {call['start_seconds']} s "
                f"(recall {call['warm_seconds']} s, then search {call['search_warm_seconds']} s"
                f"{_settle_say(call)}), "
                f"{call['start_changed_files']} files changed by the start"
                + (f"; fault: {call['fault']}" if call["fault"] else "")
                + "."
            )
    lines += [
        "",
        "| case | arm | group | state | facts stated | contradicted | tool calls | cost USD | session s | wall s |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in report["cases"]:
        stated = "-" if row["stated"] is None else f"{row['stated']}/{row['facts']}"
        contradicted = "-" if row["contradicted"] is None else row["contradicted"]
        lines.append(
            f"| {row['case']} | {row['arm']} | {row['group']} | {row['state']} | {stated} | {contradicted} | "
            f"{row['tool_calls']} | {row['cost_usd']} | {row['seconds']} | {row['wall_seconds']} |"
        )
    selection = report["selection"]
    lines += [
        "",
        f"Selection: {len(selection['selected'])} cases selected, "
        f"{len(selection.get('served', []))} in the group {suite.SERVED_GROUP!r}, "
        f"{len(selection['excluded'])} excluded.",
    ]
    lines += [f"- {row['id']}: {row['reason']}" for row in selection.get("served", [])]
    lines += [f"- {row['id']}: {row['reason']}" for row in selection["excluded"]]
    return "\n".join(lines) + "\n"
