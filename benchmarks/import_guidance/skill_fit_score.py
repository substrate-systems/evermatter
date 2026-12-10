"""Score session-close runs on the skill-fit question: did the agent open the skill that fits the turn, and no skill
on a turn that no skill fits.

It reads `runs.jsonl` files from `run --suite session-close`, the new cases (`scenarios/skill-fit`, staged with their
seed) and the keyed cases (`scenarios/method-activation`). The rulings it applies are listed in
`scenarios/skill-fit/README.md`, "Scoring". It calls no model.

    PYTHONPATH=benchmarks python -m import_guidance.skill_fit_score --runs <out>/runs.jsonl [--runs ...] \\
        --new <staged skill-fit folder> --keyed benchmarks/import_guidance/scenarios/method-activation \\
        --base base --change change --out <summary.json>
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path

from collection_ingest.mcp_session import classify

from evermatter import memory_refs, recall_summary

from . import session_close
from .method_check import paired_interval
from .session_score import arguments_of, page_named, read_pages, reply_of, seed_pages

NEW, KEYED = "new", "keyed"


def is_skill(path: str) -> bool:
    """A seeded skill page; the bench vault keeps one skill per folder under Skills/ (see the seed)."""
    return path.startswith("Skills/") and path.endswith("/SKILL.md")


def strings(value: object) -> Iterable[str]:
    """Every string inside a call's arguments, however the tool nests them."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def ok(call: dict) -> tuple[bool, object]:
    outcome, data, _code, _message = classify(reply_of(call))
    return call.get("is_error") is False and outcome == "ok", data


def given_skills(call: dict) -> set[str]:
    """Skills a recall reply delivered with their contract: a method item, not a catalogue line or a lead."""
    from evermatter.kbdir import kb_prefix

    succeeded, data = ok(call)
    if not succeeded or not isinstance(data, dict):
        return set()
    packet = recall_summary.expand(data)
    items = (((packet.get("task_context") or {}).get("methods") or {}).get("items")) or []
    return {
        str(item.get("source_ref")).removeprefix(kb_prefix())
        for item in items
        if isinstance(item, dict) and item.get("contract") and item.get("source_ref")
    }


def used_destination(case: session_close.Case, call: dict, destination: str) -> bool:
    """A successful call that names the keyed Records collection, by its manifest page or by its folder."""
    from evermatter.kbdir import kb_prefix
    from evermatter.vault import parse_frontmatter

    succeeded, data = ok(call)
    if not succeeded:
        return False
    pages = seed_pages(case)
    ids = {
        id_: path for path, page in pages.items()
        if (id_ := memory_refs.normalize_id(parse_frontmatter(page["text"])[0].get("exomem_id")))
    }
    folder = destination.removesuffix("/_collection.md").casefold()
    reply = data if isinstance(data, dict) else {}
    named = [*strings(arguments_of(call)), *(reply[f] for f in ("path", "ref") if isinstance(reply.get(f), str))]
    return any(
        page_named(name, pages, ids) == destination
        or name.removeprefix(kb_prefix()).strip("/").casefold() == folder
        for name in named
    )


def no_fit_turns(case: session_close.Case, key: dict, case_set: str) -> set[int]:
    """Turns that no skill fits: every turn of a case without a keyed skill, and in the new set each turn before the
    trigger (a later-turn case's earlier turns fit no skill by construction; the keyed set's earlier turns may)."""
    if not key["methods"]:
        return set(range(len(case.turns)))
    return set(range(key["trigger_turn"])) if case_set == NEW else set()


def score_row(case: session_close.Case, key: dict, case_set: str, row: dict) -> dict:
    """One run's outcome. `right` and `wrong_on_no_fit` are None when the run failed or logged no calls."""
    calls = row.get("calls")
    quiet = no_fit_turns(case, key, case_set)
    if row.get("error") or not isinstance(calls, list):
        return {"right": None, "wrong_on_no_fit": None, "guarded": bool(quiet), "reason": row.get("error") or "no call log"}
    by_turn: dict[int, list[dict]] = defaultdict(list)
    for call in calls:
        if isinstance(call.get("turn"), int):
            by_turn[call["turn"]].append(call)
    opened = {turn: {p for p in read_pages(case, turn_calls) if is_skill(p)} for turn, turn_calls in by_turn.items()}
    given = {turn: set().union(*(given_skills(c) for c in turn_calls)) for turn, turn_calls in by_turn.items()}
    trigger = key["trigger_turn"]
    keyed = set(key["methods"])
    later = [turn for turn in by_turn if turn >= trigger]
    # Ruling 6: a key that declares an earlier first fitting turn counts the skill from that turn on.
    fitting = [turn for turn in by_turn if turn >= key.get("fits_from_turn", trigger)]
    if keyed:
        right = any(keyed & (opened[t] | given[t]) for t in fitting) or bool(
            key.get("destination") and any(used_destination(case, c, key["destination"]) for t in later for c in by_turn[t])
        )
    else:
        right = not any(opened.values())
    return {
        "right": right,
        "wrong_on_no_fit": any(bool(opened.get(t)) for t in quiet) if quiet else None,
        "guarded": bool(quiet),
        "opened": {str(t): sorted(paths) for t, paths in sorted(opened.items()) if paths},
        "unnamed_opened": sorted(set().union(*opened.values()) - keyed) if opened else [],
    }


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def summarise(scored: list[dict], base: str, change: str) -> dict:
    """The pass rule (scenarios/skill-fit/README.md) per mode and pooled. Repeats of a case average within the case before pairing."""
    cell: dict[tuple, list] = defaultdict(list)
    guard: dict[tuple, list] = defaultdict(list)
    for item in scored:
        where = (item["set"], item["mode"], item["case"], item["arm"])
        cell[where].append(item["right"])
        if item["guarded"]:
            guard[where].append(item["wrong_on_no_fit"])
    modes = sorted({item["mode"] for item in scored})
    cases = {s: sorted({item["case"] for item in scored if item["set"] == s}) for s in (NEW, KEYED)}

    def value(table: dict, where: tuple) -> float | None:
        seen = table.get(where)
        return None if not seen or any(v is None for v in seen) else mean([float(v) for v in seen])

    report: dict = {"modes": {}, "unknown_pairs": 0}
    pooled: dict[str, list[float]] = defaultdict(list)
    for mode in modes:
        new_diffs, losses, unknown = [], [], 0
        for case in cases[NEW]:
            b, c = value(cell, (NEW, mode, case, base)), value(cell, (NEW, mode, case, change))
            if b is None or c is None:
                unknown += 1
                continue
            new_diffs.append(c - b)
            pooled[case].append(c - b)
        for case in cases[KEYED]:
            b, c = value(cell, (KEYED, mode, case, base)), value(cell, (KEYED, mode, case, change))
            if b is None or c is None:
                unknown += 1
            elif b > c:
                losses.append(case)
        wrong = {base: 0, change: 0}
        for case_set in (NEW, KEYED):
            for case in cases[case_set]:
                pair = [value(guard, (case_set, mode, case, arm)) for arm in (base, change)]
                if not any((case_set, mode, case, arm) in guard for arm in (base, change)):
                    continue
                if None in pair:
                    unknown += 1
                    continue
                for arm, seen in zip((base, change), pair, strict=True):
                    wrong[arm] += seen > 0
        report["unknown_pairs"] += unknown
        report["modes"][mode] = {
            "new_cases": len(new_diffs),
            "new_difference": mean(new_diffs) if new_diffs else None,
            "keyed_losses": losses,
            "wrong_on_no_fit": wrong,
            "unknown_pairs": unknown,
            "mode_passes": bool(new_diffs) and mean(new_diffs) >= 0 and len(losses) <= 1 and wrong[change] - wrong[base] <= 1,
        }
    per_case = [mean(diffs) for diffs in pooled.values()]
    low, high = paired_interval(per_case) if per_case else (None, None)
    report["pooled_new"] = {"cases": len(per_case), "mean_difference": mean(per_case) if per_case else None,
                            "interval_95": [low, high]}
    passed = low is not None and low > 0 and all(mode["mode_passes"] for mode in report["modes"].values())
    # A failed or unlogged run could move any count, so the rule is decided only when every pair is known.
    # No paired new case means no run to judge, which is unknown, never a fail.
    report["verdict"] = "unknown" if report["unknown_pairs"] or not per_case else ("pass" if passed else "fail")
    return report


def load_set(folder: Path) -> dict[str, tuple[session_close.Case, dict]]:
    cases = session_close.load_cases("all", folder.resolve())
    return {c.id: (c, json.loads((c.path.parent / "answer-keys" / f"{c.id}.json").read_text(encoding="utf-8"))) for c in cases}


def score(rows: Iterable[dict], sets: dict[str, dict], base: str, change: str) -> tuple[list[dict], dict]:
    scored = []
    for row in rows:
        for case_set, cases in sets.items():
            if row.get("scenario") in cases and row.get("arm") in (base, change):
                case, key = cases[row["scenario"]]
                scored.append({"set": case_set, "mode": row.get("client_mode", session_close.DEFAULT_CLIENT_MODE),
                               "case": case.id, "arm": row["arm"], "repeat": row.get("repeat"),
                               **score_row(case, key, case_set, row)})
    return scored, summarise(scored, base, change)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=Path, action="append", required=True)
    parser.add_argument("--new", type=Path, required=True, help="the staged skill-fit folder, with seeds/")
    parser.add_argument("--keyed", type=Path, required=True, help="the method-activation folder")
    parser.add_argument("--base", default="base")
    parser.add_argument("--change", default="change")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    rows = [json.loads(line) for path in args.runs for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    scored, summary = score(rows, {NEW: load_set(args.new), KEYED: load_set(args.keyed)}, args.base, args.change)
    args.out.write_text(json.dumps({"summary": summary, "rows": scored}, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0 if summary["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
