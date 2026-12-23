"""The run as data and as the table that a porting lane reads."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from read_conformance.report import EXAMPLES_PER_ROW

from evermatter import save_audit

from .compare import BLOCKING
from .declared import NOT_READ, entries
from .score import DIFFERENT, MATCHED, OPENING, UNCOMPARED, Run, Scored, silence, unheard

SCHEMA = 2


def build(runs: list[Run], source: dict[str, Any]) -> dict[str, Any]:
    steps = [step for run in runs for step in run.steps]
    declared: Counter[Any] = sum((run.declared for run in runs), Counter())
    classes: dict[str, dict[str, Any]] = {}
    for step in steps:
        for diff in step.diffs:
            entry = classes.setdefault(diff.cls, {"diffs": 0, "steps": [], "example": diff.example})
            entry["diffs"] += 1
            if step.name not in entry["steps"]:
                entry["steps"].append(step.name)
    rank = {cls: number for number, cls in enumerate(BLOCKING)}
    reasons: dict[str, list[str]] = {}
    for step in steps:
        if step.verdict == UNCOMPARED:
            reasons.setdefault(f"{step.command}: {step.python_made}", []).append(step.name)
    silent = sorted(case for case, alone in unheard(runs).items() if alone)
    commands = {}
    for command in dict.fromkeys(step.command for step in steps):
        mine = [step for step in steps if step.command == command]
        commands[command] = {
            "cases": len({step.at.case for step in mine}), "silent": sum(case.startswith(f"{command}/") for case in silent),
            "steps": len(mine),
            **_counts(mine), "carried": sum(step.carried for step in mine),
        }
    layouts = {}
    for layout in dict.fromkeys(run.layout for run in runs):
        there = [run for run in runs if run.layout == layout]
        layouts[layout] = {
            "steps": sum(len(run.steps) for run in there), **_counts([step for run in there for step in run.steps]),
            "commits": dict(sum((run.commits for run in there), Counter())),
        }
    left_out: dict[str, list[str]] = {}
    for step in steps:
        for name in step.advice_left_out:
            left_out.setdefault(name, []).append(step.name)
    minted: dict[str, set[str]] = {}
    for run in runs:
        for tool, sites in run.minted.items():
            minted.setdefault(tool, set()).update(sites)
    return {
        "schema": SCHEMA, "source": source,
        "steps": len(steps), **_counts(steps), "layouts": layouts,
        "commands": commands, "silent": {case: max(silence(case, run.layout) for run in runs) for case in silent},
        "uncompared_reasons": dict(sorted(reasons.items())),
        "advice_left_out": dict(sorted(left_out.items())),
        "classes": dict(sorted(classes.items(), key=lambda pair: (rank.get(pair[0], len(rank)), pair[0]))),
        "broken": [line for run in runs for line in run.broken],
        "normalised": {"|".join(entry): {"reason": why.reason, "used": declared[entry]}
                       for entry, why in entries(source["candidate"]).items()},
        "not_read": NOT_READ, "titles_waited": sum(step.titles_waited for step in steps),
        "titles_behind": sum(step.titles_waited and not step.python_made for step in steps) if source["candidate"] == "served" else 0,
        "audits": {f"{run.layout} {run.fixture}": run.audit for run in runs if run.audit},
        "minted": {tool: sorted(sites) for tool, sites in sorted(minted.items()) if sites},
    }


def failed(board: dict[str, Any]) -> bool:
    """Whether a step differs, a case is broken, or the daily audit finds a page that the engine wrote to be different."""
    return bool(board["different"] or board["broken"] or _audited_different(board))


def _audited_different(board: dict[str, Any]) -> list[str]:
    return [fixture for fixture, audit in board["audits"].items() if audit["state"] == save_audit.DIFFERENT]


def _counts(steps: list[Scored]) -> dict[str, int]:
    """The steps of the candidate's own that match, those that differ, and those that Python made in both twins."""
    found = Counter(step.verdict for step in steps if step.at != OPENING or step.diffs)
    return {verdict: found[verdict] for verdict in (MATCHED, DIFFERENT, UNCOMPARED)}


def markdown(board: dict[str, Any]) -> str:
    source = board["source"]
    lines = ["# Write-path conformance", "",
             f"Candidate: `{source['candidate']}`; fixtures: {', '.join(source['fixtures'])}.", ""]
    if board["broken"]:
        lines += [f"> **THE RUN PROVES NOTHING: {len(board['broken'])} fault(s) in the reference or in the cases.**", ""]
        lines += [*(f"- {line}" for line in board["broken"]), ""]
    blocking = [cls for cls in board["classes"] if cls in BLOCKING]
    if blocking:
        lines += [f"> **BLOCKING: {', '.join(blocking)}.** The switch waits for these whatever else matches.", ""]
    if different := _audited_different(board):
        lines += [f"> **The daily audit finds a difference in the engine's own saves: {', '.join(different)}.** See below.", ""]
    lines += [f"Steps: {board['steps']}; matched: {board['matched']}; different: {board['different']}; "
              f"uncompared: {board['uncompared']}.", "",
              *(f"- Layout {layout}: {row['steps']} steps, {row['matched']} matched, {row['different']} different, "
                f"{row['uncompared']} uncompared{_commits(row['commits'])}." for layout, row in board["layouts"].items()), "",
              "| command | cases | of these without a save of the candidate's own | steps | matched | different | uncompared "
              "| carried values |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for command, row in board["commands"].items():
        lines.append(f"| {command} | {row['cases']} | {row['silent']} | {row['steps']} | {row['matched']} | {row['different']} "
                     f"| {row['uncompared']} | {row['carried']} |")
    if board["silent"]:
        lines += ["", "| Case that compares none of the candidate's own saves | why |", "|---|---|"]
        lines += [f"| {case} | {why or '**not said**'} |" for case, why in board["silent"].items()]
    if board["uncompared_reasons"]:
        lines += ["", "| Python made it in both twins, so uncompared | steps |", "|---|---|"]
        lines += [f"| {reason} | {', '.join(names)} |" for reason, names in board["uncompared_reasons"].items()]
    if board["advice_left_out"]:
        lines += ["", "| Advice of Python's that the engine's reply says it left out, so neither equal nor different | steps |",
                  "|---|---|"]
        lines += [f"| {name} | {', '.join(names)} |" for name, names in board["advice_left_out"].items()]
    if board["classes"]:
        lines += ["", "| class | differences | steps | first example |", "|---|---:|---|---|"]
        for cls, entry in board["classes"].items():
            label = f"**{cls}**" if cls in BLOCKING else f"`{cls}`"
            example = entry["example"].replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {label} | {entry['diffs']} | {', '.join(entry['steps'][:EXAMPLES_PER_ROW])} | {example} |")
    lines += ["", "## Declared, not compared", "", "| value | reason | differed |", "|---|---|---:|"]
    lines += [f"| `{name.replace('|', ' / ')}` | {entry['reason']} | {entry['used'] or 'never'} |"
              for name, entry in board["normalised"].items()]
    lines += [f"| file `{name}` | {reason} | not read |" for name, reason in board["not_read"].items()]
    if board["titles_waited"]:
        lines += ["", f"Before {board['titles_waited']} of the saves Python's title index stood behind the store, and Python "
                      "waited for it. Without the wait Python warns `title_check_unavailable` and takes the file name "
                      f"from the folder alone. The engine made {board['titles_behind']} of these saves and waited for none."]
    for fixture, audit in board["audits"].items():
        lines += ["", f"The daily audit (`save_audit`) of the engine's own saves in `{fixture}`: {audit['state']}."]
        lines += [f"- {command}: {checks}" for command, checks in audit["commands"].items()]
        lines += [f"- {example['command']} {example['check']} {example['page']}: {', '.join(example['classes'])}"
                  for example in audit["examples"]]
    if board["minted"]:
        lines += ["", "## Random values that a save stores", "", "| command | drawn by |", "|---|---|"]
        lines += [f"| {tool} | {', '.join(f'`{site}`' for site in sites)} |" for tool, sites in board["minted"].items()]
    return "\n".join(lines) + "\n"


def _commits(made: dict[str, int]) -> str:
    return "; commits by " + ", ".join(f"{who} {count}" for who, count in sorted(made.items())) if made else ""


def write(board: dict[str, Any], directory: Path) -> tuple[Path, Path]:
    data, table = directory / "conformance.json", directory / "conformance.md"
    data.write_text(json.dumps(board, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    table.write_text(markdown(board), encoding="utf-8")
    return data, table
