"""Grade every answer fact by fact, blind to the arm.

The judge reads the question, the date it was asked, the key's facts with the source passage each rests on,
and the answer; nothing else. Items carry opaque ids in a seeded order. An item's id also hashes what the
judge reads, so an answer whose key or text changed is a new item and is judged again. The map from an item
to its case and arm lives in ``unblinding.json`` beside the judge's directory, which no judge call receives.
A seeded share of the items is judged twice; the report is incomplete when the two passes agree on too few
facts. A second judge of another backend may re-judge a seeded sample in a directory of its own
(``rejudge_sample``), for agreement only.
"""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path

from ..judging import (
    Judge,
    JudgeSpec,
    failed_judgements,
    grade_item,
    judge_all,
    read_rows,
    write_sample,
)

SEED = 20261204
REJUDGE_FRACTION = 0.2
JUDGE_TIMEOUT_SECONDS = 600
#: The three ways a fact can stand in an answer: a closed set this rubric defines.
VERDICTS = ("stated", "missing", "contradicted")

RUBRIC = """You grade one answer against a key. You see the question, the date it was asked, the key's facts with the source passage each one comes from, and the answer. You see nothing else.

For each fact of the key, return its number and one verdict:
- stated: the answer states this fact, in any wording. Extra detail is fine.
- missing: the answer does not state it. A hedge, a refusal or "I could not find it" is missing.
- contradicted: the answer states something that conflicts with the fact.
Then give a one-sentence reason for each verdict.

Judge only the key's facts. Ignore style, length and everything else in the answer."""


def schema() -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["facts"],
        "properties": {
            "facts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["n", "verdict", "reason"],
                    "properties": {
                        "n": {"type": "integer"},
                        "verdict": {"type": "string", "enum": list(VERDICTS)},
                        "reason": {"type": "string"},
                    },
                },
            }
        },
    }


def build_prompt(item: dict) -> str:
    """Exactly what a judge reads for one item."""
    facts = "\n".join(
        f"{n}. {fact['fact']}"
        + (f"\n   source passage: {fact['quote']}" if fact.get("quote") else "")
        for n, fact in enumerate(item["facts"], 1)
    )
    return f"{RUBRIC}\n\nQUESTION (asked on {item['as_of']}):\n{item['question']}\n\nKEY FACTS:\n{facts}\n\nANSWER:\n{item['answer']}"


def verdict_problem(verdict: dict, facts: int) -> str | None:
    """Why a verdict cannot be scored, so that the judge is asked again; None when it can."""
    numbers = [f.get("n") for f in verdict.get("facts") or []]
    if sorted(numbers) != list(range(1, facts + 1)):
        return f"the verdict must grade facts 1 to {facts} once each, not {numbers}"
    if any(f.get("verdict") not in VERDICTS for f in verdict["facts"]):
        return f"each verdict must be one of {', '.join(VERDICTS)}"
    return None


def opaque(case_id: str, arm: str, item: dict) -> str:
    """An item id that names neither the case nor the arm, and changes when what the judge reads changes."""
    read = json.dumps(item, sort_keys=True, ensure_ascii=False)
    return "it-" + hashlib.sha256(f"{SEED}:{case_id}:{arm}:{read}".encode()).hexdigest()[:12]


def pool(run_dir: Path, cases: dict[str, dict]) -> list[dict]:
    """Write every answered session as an item, and the unblinding map apart from them."""
    judge_dir = run_dir / "judge"
    items, unblinding = [], {}
    for path in sorted(run_dir.glob("arms/*/sessions/*/session.json")):
        session = json.loads(path.read_text())
        if session["status"] != "answered":
            continue
        case = cases[session["case"]]
        item = {
            "question": case["turn"],
            "as_of": case["as_of"],
            "facts": [{"fact": f["fact"], "quote": f.get("quote")} for f in case["answer_facts"]],
            "answer": session["reply"],
        }
        item_id = opaque(case["id"], session["arm"], item)
        unblinding[item_id] = {"case": case["id"], "arm": session["arm"]}
        items.append({"id": item_id, **item})
    random.Random(SEED).shuffle(items)
    judge_dir.mkdir(parents=True, exist_ok=True)
    lines = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in items)
    items_file = judge_dir / "items.jsonl"
    if items_file.exists() and items_file.read_text() != lines:
        # New sessions, or a changed key or answer, make new items; a verdict on an old item is never reused.
        print(f"{items_file}: the items changed; judging the new ones", flush=True)
    items_file.write_text(lines)
    (run_dir / "unblinding.json").write_text(json.dumps(unblinding, indent=2))
    return items


def judge_items(
    judge_dir: Path, spec: JudgeSpec, items: list[dict], jobs: int, rejudge: float
) -> None:
    def grade(item: dict, judge: Judge, pass_name: str) -> dict:
        return grade_item(
            judge,
            item["id"],
            build_prompt(item),
            schema(),
            out_dir=judge_dir,
            pass_name=pass_name,
            timeout=JUDGE_TIMEOUT_SECONDS,
            problem=lambda verdict: verdict_problem(verdict, len(item["facts"])),
        )

    judge_all(judge_dir, spec, items, grade, rejudge_fraction=rejudge, jobs=jobs, seed=SEED)


def judge(run_dir: Path, spec: JudgeSpec, cases: dict[str, dict], jobs: int) -> None:
    judge_items(run_dir / "judge", spec, pool(run_dir, cases), jobs, REJUDGE_FRACTION)


def rejudge_sample(run_dir: Path, spec: JudgeSpec, jobs: int) -> dict:
    """Judge a seeded share of the run's items with a second judge, in ``judge-<backend>-sample``: description only."""
    sample_run = run_dir / f"judge-{spec.backend}-sample"
    sampled = write_sample(run_dir, sample_run, REJUDGE_FRACTION, SEED)
    items = [
        json.loads(line) for line in (sample_run / "judge" / "items.jsonl").read_text().splitlines()
    ]
    judge_items(sample_run / "judge", spec, items, jobs, 0.0)
    first = verdicts_of(run_dir / "judge" / "verdicts.jsonl")
    other = verdicts_of(sample_run / "judge" / "verdicts.jsonl")
    return {
        "judge": spec.record(),
        "judge_family": spec.family,
        "description_only": "the report reads the first judge's verdicts only",
        "items_sampled": sampled,
        **fact_agreement(first, other),
    }


def verdicts_of(path: Path) -> dict[str, dict]:
    return {row["id"]: row["verdict"] for row in read_rows(path) if row["verdict"]}


def fact_agreement(first: dict[str, dict], again: dict[str, dict]) -> dict:
    """How often a second judgement of a fact gives the first one's verdict; ``rate`` None when none was judged twice."""
    pairs = [
        (a["verdict"], b["verdict"])
        for item in again
        if item in first
        for a, b in zip(
            sorted(first[item]["facts"], key=lambda f: f["n"]),
            sorted(again[item]["facts"], key=lambda f: f["n"]),
            strict=True,
        )
    ]
    same = sum(a == b for a, b in pairs)
    return {
        "items": len([i for i in again if i in first]),
        "facts": len(pairs),
        "agree": same,
        "rate": same / len(pairs) if pairs else None,
    }


def current_ids(run_dir: Path) -> set[str]:
    """The items of the run's current sessions; verdicts on earlier items stay on disk but count for nothing."""
    unblinding = run_dir / "unblinding.json"
    return set(json.loads(unblinding.read_text())) if unblinding.exists() else set()


def agreement(run_dir: Path) -> dict:
    """The first judge's agreement with itself on the current items it judged twice."""
    ids = current_ids(run_dir)
    first = verdicts_of(run_dir / "judge" / "verdicts.jsonl")
    again = verdicts_of(run_dir / "judge" / "rejudge.jsonl")
    return fact_agreement(
        {i: v for i, v in first.items() if i in ids}, {i: v for i, v in again.items() if i in ids}
    )


def failed(run_dir: Path) -> list[str]:
    """The current items whose judgement failed."""
    ids = current_ids(run_dir)
    return [row for row in failed_judgements(run_dir / "judge") if row.split(" ", 1)[0] in ids]


def judge_cost_usd(run_dir: Path) -> float:
    """What the judge CLI priced its calls at; on the subscription nothing is billed."""
    return round(
        sum(
            row.get("judge_cost_usd") or 0.0
            for name in ("verdicts", "rejudge")
            for row in read_rows(run_dir / "judge" / f"{name}.jsonl")
        ),
        4,
    )
