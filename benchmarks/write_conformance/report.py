"""The run as data and as a table."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from read_conformance.report import EXAMPLES_PER_ROW

from evermatter import save_audit

from .compare import BLOCKING
from .declared import NOT_READ, entries
from .histories import History
from .score import (
    DIFFERENT,
    MATCHED,
    OPENING,
    READS,
    UNCOMPARED,
    Run,
    Scored,
    by_core,
    compared,
    kept,
    silence,
    thin,
    unheard,
)

SCHEMA = 2


def _served(steps: list[Scored]) -> dict[str, dict[str, int]]:
    """Count a routed save under its own command. Keep reads and other unrouted calls with the case they prepare."""
    groups: dict[str, list[Scored]] = {}
    for step in steps:
        if step.at != OPENING:
            groups.setdefault(step.command, [])
            groups.setdefault(step.command if step.python_made == READS else step.tool, []).append(step)
    result = {}
    for command, group in groups.items():
        own = [step for step in group if step.python_made is None]
        result[command] = {
            "engine": len(own), "matched": sum(not step.diffs for step in own), "different": sum(bool(step.diffs) for step in own),
            "uncompared": sum(step.verdict == UNCOMPARED for step in group),
            "handed_back": sum(step.python_made not in (None, READS) for step in group),
            "preparation": sum(step.python_made == READS for step in group),
            "other_differences": sum(bool(step.python_made and step.diffs) for step in group),
        }
    return result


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
        "by_save": _served(steps) if source["candidate"] == "served" else {},
        "steps": len(steps), **_counts(steps), "layouts": layouts,
        "kept": len(kept(runs)), "commands": commands, "silent": {case: max(silence(case, run.layout) for run in runs) for case in silent},
        "uncompared_reasons": dict(sorted(reasons.items())),
        "advice_left_out": dict(sorted(left_out.items())),
        "classes": dict(sorted(classes.items(), key=lambda pair: (rank.get(pair[0], len(rank)), pair[0]))),
        "broken": [line for run in runs for line in run.broken],
        "normalised": {"|".join(entry): {"reason": why.reason, "used": declared[entry]}
                       for entry, why in entries(source["candidate"]).items()},
        "title_waits": [f"{at.case}#{at.step} {run.layout}" for run in runs for at in run.title_waits],
        "not_read": NOT_READ, "titles_waited": sum(step.titles_waited for step in steps),
        "titles_behind": sum(step.titles_waited and not step.python_made for step in steps) if source["candidate"] == "served" else 0,
        "audits": {f"{run.layout} {run.fixture}": run.audit for run in runs if run.audit},
        "minted": {tool: sorted(sites) for tool, sites in sorted(minted.items()) if sites},
    }


def failed(board: dict[str, Any]) -> bool:
    """Whether a step differs, a case is broken, or the daily audit finds a page that the engine wrote to be different, blames
    a save for more than its request, or does not find a fault that was planted in one. A run of the core's transaction in
    which it committed nothing fails too: it held Python against Python."""
    idle = board.get("source", {}).get("candidate") == "planned" and not any(
        layout["commits"].get("core") for layout in board["layouts"].values())
    return bool(board["different"] or board["broken"] or idle or _audited_different(board)
                or any(unseen(audit) or blamed(audit) for audit in board["audits"].values()))


def _audited_different(board: dict[str, Any]) -> list[str]:
    return [fixture for fixture, audit in board["audits"].items() if audit["state"] == save_audit.DIFFERENT]


def unseen(audit: dict[str, Any]) -> list[str]:
    """The faults planted in the core's right saves (`planted`) that the daily audit neither found nor said it cannot judge."""
    return [f"{command} {fault}: found {count['found']} and left {count['unjudged']} unjudged of {count['planted']}, not in "
            f"{count['missed']}" for command, faults in audit["planted"].items() for fault, count in faults.items()
            if count["found"] + count["unjudged"] != count["planted"]]


def blamed(audit: dict[str, Any]) -> list[str]:
    """The saves of the core that the rules on the request blame. They got no planted fault, so nothing else speaks for them."""
    return [f"{command} {reason}: {count['saves']} saves, the first of them {count['first']}"
            for command, reasons in audit["without_a_fault"].items() for reason, count in reasons.items() if ":" in reason]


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
    if board["by_save"]:
        lines += ["", "| routed command | engine | matched | different | handed back | preparation | differences outside engine |",
                  "|---|---:|---:|---:|---:|---:|---:|"]
        for command, row in board["by_save"].items():
            lines.append(f"| {command} | {row['engine']} | {row['matched']} | {row['different']} | {row['handed_back']} "
                         f"| {row['preparation']} | {row['other_differences']} |")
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
    if board["title_waits"]:
        lines += ["", "Reads with equal title targets where only one twin waited for the index: " + ", ".join(board["title_waits"])]
    if board["titles_waited"]:
        lines += ["", f"Before {board['titles_waited']} of the saves Python's title index stood behind the store, and Python "
                      "waited for it. Without the wait Python warns `title_check_unavailable` and takes the file name "
                      f"from the folder alone. The engine made {board['titles_behind']} of these saves and waited for none."]
    for fixture, audit in board["audits"].items():
        lines += ["", f"The daily audit (`save_audit`) of the engine's own saves in `{fixture}`: {audit['state']}."]
        lines += [f"- {command}: {checks}" for command, checks in audit["commands"].items()]
        lines += [f"- {example['command']} {example['check']} {example['page']}: {', '.join(example['classes'])}"
                  for example in audit["examples"]]
        lines += [f"- planted in {command}, and of these unjudged: " + ", ".join(
                      f"{fault} {count['planted']}" + (f" ({count['unjudged']})" if count["unjudged"] else "") for fault, count in faults.items())
                  for command, faults in audit["planted"].items()]
        lines += [f"- NOT FOUND: {line}" for line in unseen(audit)]
        lines += [f"- BLAMED: {line}" for line in blamed(audit)]
        lines += [f"- no fault planted in {command}, because its saves were not judged: " + ", ".join(
                      f"{reason} {count['saves']}" for reason, count in sorted(reasons.items()) if ":" not in reason)
                  for command, reasons in audit["without_a_fault"].items() if any(":" not in reason for reason in reasons)]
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


def history(made: History, run: Run, candidate: str, commands: Sequence[str]) -> dict[str, Any]:
    """What one history showed in one layout. ``commands`` are those that the candidate's core saves, or none without a core."""
    judged = {step.at.step: step for step in run.steps if step.at != OPENING}
    saves = [save for save in made.saves if save.step in judged]
    asked, core = by_core(made, run, commands)
    apart = [step for step in run.steps if step.diffs]
    windows = {made.window(step.at.step) for step in apart if step.at != OPENING}
    ended = {window for window in windows if window >= compared(made, run)}  # one that the run did not finish
    inside = [save for save in saves if save.other]
    told: dict[str, Any] = {
        "seed": made.seed, "layout": run.layout, "steps": len(made.saves), "saves": len(saves),
        "asked_of_the_core": dict(asked), "by_the_core": dict(core),
        "handed_back": dict(sorted(Counter(
            f"{save.command}: {judged[save.step].python_made}" for save in saves
            if save.command in commands and judged[save.step].python_made is not None).items())),
        "second_writer": {
            "inside_a_save": len(inside), "of_these_the_core_saved": sum(judged[save.step].python_made is None for save in inside)
            if commands else 0, "between_two_saves": sum(step in judged for step in made.between),
        },
        "comparisons": compared(made, run), "comparisons_due": len(made.checks), "comparisons_that_differed": len(windows - ended),
        "red": [*run.broken, *thin(made, run, commands), *((*unseen(run.audit), *blamed(run.audit)) if run.audit else ())], "first": None,
        "asked": {command: checks["asked"] for command, checks in run.audit["commands"].items()} if run.audit else {},
        "planted": run.audit["planted"] if run.audit else {},
    }
    if run.audit and run.audit["state"] == save_audit.DIFFERENT:
        steps = [made.shortest(at.step) for at in run.audited]
        told["red"].append(
            f"the daily audit finds a difference in the core's own saves: {run.audit['examples']}"
            + (f". These are the saves {steps}. Again: `{_again(made, steps[0], candidate, run.layout)}`" if steps else ""))
    if apart and apart[0].at == OPENING:
        told["red"].append(f"the twins differ before the first save: {apart[0].diffs[0].example}")
    elif apart:
        told["first"] = _first(made, judged, apart[0], candidate, run.layout, commands)
        told["red"].insert(0, f"comparisons that differ: {len(windows - ended)}"
                              + (", and the saves after the last one differ too" if ended else ""))
    return told


def _first(
    made: History, judged: dict[int, Scored], apart: Scored, candidate: str, layout: str, commands: Sequence[str],
) -> dict[str, Any]:
    """The first difference, with the window that it is in."""
    window, shortest = made.window(apart.at.step), made.shortest(apart.at.step)

    def maker(step: int) -> str:
        if step not in judged:
            return "not reached"
        if judged[step].python_made is not None:
            return f"Python ({judged[step].python_made})"
        return "core" if commands else "candidate"

    examples: dict[str, str] = {}
    for step in judged.values():
        if made.window(step.at.step) == window:
            for diff in step.diffs:
                examples.setdefault(diff.cls, diff.example)
    return {
        "window": window + 1, "step": apart.at.step, "tool": apart.tool, "after_save": shortest,
        "saves": [{"save": save.number, "step": save.step, "tool": judged[save.step].tool if save.step in judged else "",
                   "kind": save.kind, "by": maker(save.step), "second_writer": save.other} for save in made.saves_in(window)],
        "classes": examples,
        "again": _again(made, shortest, candidate, layout),
    }


def _again(made: History, steps: int, candidate: str, layout: str) -> str:
    return f"python -m write_conformance --history {made.seed} --steps {steps} --candidate {candidate} --layout {layout}"


def histories_markdown(told: list[dict[str, Any]], candidate: str) -> str:
    lines = ["# Save histories", "", f"Candidate: `{candidate}`.", ""]
    for one in told:
        writer = one["second_writer"]
        by = ", ".join(f"{command} {one['by_the_core'].get(command, 0)} of {count}" for command, count in one["asked_of_the_core"].items())
        lines += [
            f"## Seed {one['seed']}, layout {one['layout']}: {'RED' if one['red'] else 'no difference'}", "",
            *(f"- **{reason}**" for reason in one["red"]),
            f"- Saves asked: {one['saves']} of {one['steps']}.",
            *([f"- Saves by the core: {sum(one['by_the_core'].values())} of {sum(one['asked_of_the_core'].values())} "
               f"that ported commands asked for ({by})."] if by else []),
            *([f"- Handed back to Python: {', '.join(f'{reason} {count}' for reason, count in one['handed_back'].items())}."]
              if one["handed_back"] else []),
            f"- Commits of the second writer: {writer['inside_a_save']} inside a save"
            + (f", of which the core made {writer['of_these_the_core_saved']}" if by else "")
            + f"; {writer['between_two_saves']} between two saves.",
            f"- Comparisons made: {one['comparisons']} of {one['comparisons_due']}; that differed: {one['comparisons_that_differed']}.", "",
        ]
        if first := one["first"]:
            lines += [
                f"The first difference is in comparison {first['window']}, at save {first['after_save']} "
                f"(step {first['step']}, `{first['tool']}`). Later differences may follow from it.", "",
                "| save | tool | kind | made by | second writer inside |", "|---:|---|---|---|---|",
                *(f"| {save['save']} | {save['tool']} | {save['kind']} | {save['by']} | {save['second_writer']} |" for save in first["saves"]),
                "", "| class | first example |", "|---|---|",
                *(f"| {f'**{cls}**' if cls in BLOCKING else f'`{cls}`'} | {example.replace('|', chr(92) + '|').replace(chr(10), ' ')} |"
                  for cls, example in first["classes"].items()),
                "", f"Again with the fewest saves: `{first['again']}`", "",
            ]
    return "\n".join(lines) + "\n"
