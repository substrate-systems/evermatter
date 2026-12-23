"""The scoreboard as data and as a table, and the ratchet that guards it."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .classify import BLOCKING, GOVERNANCE, TRUTH
from .score import DIFF, MATCHED, NOT_PORTED, UNCOMPARED, Scored, has_class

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
            NOT_PORTED: kinds[NOT_PORTED],
            DIFF: kinds[DIFF],
            UNCOMPARED: dict(sorted(Counter(item.outcome.partition(":")[2] for item in mine if item.kind == UNCOMPARED).items())),
            "classes": dict(sorted(diffs.items(), key=lambda pair: (pair[0] not in BLOCKING, pair[0]))),
            "matched_ids": sorted(item.id for item in mine if item.kind == MATCHED),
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
    """The table a porting lane reads: one summary, then one section per operation."""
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
    lines += ["| op | total | matched | not ported | diff | uncompared |", "|---|---:|---:|---:|---:|---:|"]
    for op in OPS:
        entry = board["by_op"][op]
        lines.append(f"| {op} | {entry['total']} | {entry[MATCHED]} | {entry[NOT_PORTED]} | {entry[DIFF]} "
                     f"| {sum(entry[UNCOMPARED].values())} |")
    lines.append(f"| **all** | {board['total']} | {board['matched']} | "
                 f"{sum(e[NOT_PORTED] for e in board['by_op'].values())} | {sum(e[DIFF] for e in board['by_op'].values())} "
                 f"| {sum(sum(e[UNCOMPARED].values()) for e in board['by_op'].values())} |")
    for op in OPS:
        entry = board["by_op"][op]
        lines += ["", f"## {op}", "", "| outcome | cases | examples |", "|---|---:|---|",
                  f"| matched | {entry[MATCHED]} | |", f"| not ported | {entry[NOT_PORTED]} | |"]
        for cls, data in entry["classes"].items():
            label = f"**{cls}**" if cls in BLOCKING else f"`{cls}`"
            lines.append(f"| diff {label} | {data['cases']} | {', '.join(data['examples'])} |")
        for reason, count in entry[UNCOMPARED].items():
            lines.append(f"| uncompared `{reason}` | {count} | |")
    return "\n".join(lines) + "\n"


def baseline_of(board: dict[str, Any]) -> dict[str, Any]:
    """What the ratchet keeps: the matched case ids, per operation, and the counts they add up to."""
    return {
        "schema": SCHEMA,
        "profile": board["source"]["profile"],
        "total": board["total"],
        "matched": board["matched"],
        "by_op": {op: {"total": entry["total"], MATCHED: entry[MATCHED], "matched_ids": entry["matched_ids"]}
                  for op, entry in board["by_op"].items()},
    }


def ratchet(board: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    """The reasons the run is worse than the baseline; empty when it holds. Any blocking diff is one."""
    failures = []
    if baseline["profile"] != board["source"]["profile"]:
        failures.append(f"the baseline is for the {baseline['profile']} profile, this run used {board['source']['profile']}")
    for cls in BLOCKING:
        if cases := board[f"{cls}_cases"]:
            failures.append(f"{cls} diffs in {len(cases)} case(s): {', '.join(cases[:EXAMPLES_PER_ROW])}")
    if board["matched"] < baseline["matched"]:
        failures.append(f"matched fell from {baseline['matched']} to {board['matched']}")
    for op, kept in baseline["by_op"].items():
        now = board["by_op"].get(op, {}).get("matched_ids", [])
        if len(now) < kept[MATCHED]:
            failures.append(f"{op}: matched fell from {kept[MATCHED]} to {len(now)}")
        lost = sorted(set(kept["matched_ids"]) - set(now))
        if lost:
            failures.append(f"{op}: no longer matched: {', '.join(lost[:EXAMPLES_PER_ROW])}")
    return failures


def write(board: dict[str, Any], directory: Path) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    data, table = directory / "scoreboard.json", directory / "scoreboard.md"
    data.write_text(json.dumps(board, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    table.write_text(markdown(board), encoding="utf-8")
    return data, table
