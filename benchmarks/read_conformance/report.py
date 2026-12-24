"""The scoreboard as data and as a table, and the ratchet that guards it."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .classify import BLOCKING, GOVERNANCE, TRUTH
from .score import DIFF, MATCHED, NOT_SERVED, UNCOMPARED, Scored, has_class

SCHEMA = 1
EXAMPLES_PER_ROW = 3
OPS = ("read", "records", "recall", "search")


def build(scored: list[Scored], source: dict[str, Any]) -> dict[str, Any]:
    """The scoreboard: totals per operation, then each diff class and each uncompared reason with examples."""
    by_op: dict[str, dict[str, Any]] = {}
    for op in OPS:
        mine = [item for item in scored if item.op == op]
        diffs: dict[str, dict[str, Any]] = defaultdict(lambda: {"cases": 0, "examples": [], "diff": ""})
        for item in mine:
            for cls in item.classes:
                entry = diffs[cls]
                entry["cases"] += 1
                if len(entry["examples"]) < EXAMPLES_PER_ROW:
                    entry["examples"].append(item.id)
                entry["diff"] = entry["diff"] or item.examples.get(cls, "")
        kinds = Counter(item.kind for item in mine)
        by_op[op] = {
            "total": len(mine),
            MATCHED: kinds[MATCHED],
            NOT_SERVED: kinds[NOT_SERVED],
            DIFF: kinds[DIFF],
            UNCOMPARED: dict(sorted(Counter(item.outcome.partition(":")[2] for item in mine if item.kind == UNCOMPARED).items())),
            "classes": dict(sorted(diffs.items(), key=lambda pair: (pair[0] not in BLOCKING, pair[0]))),
        }
    return {
        "schema": SCHEMA,
        "source": source,
        "total": len(scored),
        "matched": sum(1 for item in scored if item.kind == MATCHED),
        "governance_cases": sorted(item.id for item in scored if has_class(item, GOVERNANCE)),
        "truth_cases": sorted(item.id for item in scored if has_class(item, TRUTH)),
        "by_op": by_op,
        "cases": [item.row() for item in scored],
    }


def markdown(board: dict[str, Any]) -> str:
    """The table that porting work reads: one summary, then one section per operation that the read door serves."""
    lines = ["# Read-path conformance scoreboard", ""]
    governance = board["governance_cases"]
    if governance:
        lines += [f"> **GOVERNANCE DIFFS: {len(governance)} case(s) carry a page, unit or path that Python's reply does "
                  f"not. This blocks the switch.** Cases: {', '.join(governance[:EXAMPLES_PER_ROW])}", ""]
    else:
        lines += ["Governance diffs: none.", ""]
    truth = board["truth_cases"]
    if truth:
        lines += [f"> **TRUTH DIFFS: {len(truth)} case(s) lose a source, or change what the reply says about currency, doubt "
                  f"or coverage. This blocks the switch.** Cases: {', '.join(truth[:EXAMPLES_PER_ROW])}", ""]
    else:
        lines += ["Truth diffs: none.", ""]
    source = board["source"]
    lines += [f"Cases: `{source.get('cases')}`; engine: `{source.get('engine') or 'none'}`; "
              f"profile: `{source.get('profile')}`.", ""]
    lines += ["| op | total | matched | not served | diff | uncompared |", "|---|---:|---:|---:|---:|---:|"]
    for op in OPS:
        entry = board["by_op"][op]
        lines.append(f"| {op} | {entry['total']} | {entry[MATCHED]} | {entry[NOT_SERVED]} | {entry[DIFF]} "
                     f"| {sum(entry[UNCOMPARED].values())} |")
    lines.append(f"| **all** | {board['total']} | {board['matched']} | "
                 f"{sum(e[NOT_SERVED] for e in board['by_op'].values())} | {sum(e[DIFF] for e in board['by_op'].values())} "
                 f"| {sum(sum(e[UNCOMPARED].values()) for e in board['by_op'].values())} |")
    for op in OPS:
        entry = board["by_op"][op]
        if entry[NOT_SERVED]:
            lines += ["", f"## {op}", "", "Not served: the read door gives this operation to no engine, so Python answers it."]
            continue
        lines += ["", f"## {op}", "", "| outcome | cases | examples |", "|---|---:|---|",
                  f"| matched | {entry[MATCHED]} | |"]
        for cls, data in entry["classes"].items():
            label = f"**{cls}**" if cls in BLOCKING else f"`{cls}`"
            lines.append(f"| diff {label} | {data['cases']} | {', '.join(data['examples'])} |")
        for reason, count in entry[UNCOMPARED].items():
            lines.append(f"| uncompared `{reason}` | {count} | |")
    return "\n".join(lines) + "\n"


def _outcomes(board: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """Each case's kind and what follows it: the class of a diff, or the reason of a case without a comparison."""
    return {row["id"]: row["outcome"].partition(":")[::2] for row in board["cases"]}


def baseline_of(board: dict[str, Any]) -> dict[str, Any]:
    """What the ratchet keeps: the cases that must match, and each case that the engine refused or that could not be
    compared, with the reason. It holds no count, since each run counts its own cases."""
    outcomes = _outcomes(board)
    return {
        "profile": board["source"]["profile"],
        "must_match": sorted(case_id for case_id, (kind, _) in outcomes.items() if kind == MATCHED),
        "not_compared": {case_id: reason for case_id, (kind, reason) in outcomes.items() if kind == UNCOMPARED},
    }


def ratchet(board: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    """The reasons the run is worse than the baseline; empty when it holds.

    Any difference is one, whatever the baseline holds, and so is a case without a comparison that the baseline does not
    name with that reason. So is an operation that the door serves and of which the engine answered no case: a baseline
    from such a run names every case as not compared, and would pass an engine that refuses all.
    """
    failures = []
    if baseline["profile"] != board["source"]["profile"]:
        failures.append(f"the baseline is for the {baseline['profile']} profile, this run used {board['source']['profile']}")
    outcomes = _outcomes(board)
    failures += [f"{case_id} differs: {cls}" for case_id, (kind, cls) in outcomes.items() if kind == DIFF]
    for op, entry in board["by_op"].items():
        if entry["total"] and not (entry[MATCHED] or entry[DIFF] or entry[NOT_SERVED]):
            failures.append(f"the engine answered no {op} case: {', '.join(entry[UNCOMPARED])}")
    stored = baseline["not_compared"]
    failures += [f"{case_id} was not compared ({reason}), and the baseline "
                 + (f"names it with {stored[case_id]}" if case_id in stored else "does not name it")
                 for case_id, (kind, reason) in outcomes.items()
                 if kind == UNCOMPARED and case_id not in baseline["must_match"] and stored.get(case_id) != reason]
    for case_id in baseline["must_match"]:
        kind, more = outcomes.get(case_id, ("not in the run", ""))
        if kind not in (MATCHED, DIFF):
            failures.append(f"{case_id} must match and is {kind}{more and f' ({more})'}")
    return failures


def compared_now(board: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    """The cases that the baseline names as not compared and that match in this run: the list can lose them."""
    outcomes = _outcomes(board)
    return [case_id for case_id in baseline["not_compared"] if outcomes.get(case_id, ("",))[0] == MATCHED]


def write(board: dict[str, Any], directory: Path) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    data, table = directory / "scoreboard.json", directory / "scoreboard.md"
    data.write_text(json.dumps(board, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    table.write_text(markdown(board), encoding="utf-8")
    return data, table
