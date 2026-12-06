"""Measures of the speech vocabulary hints evaluation: one row per (case, arm) and a summary per arm.

Engine-free: it reads run files and the case directory, and decides nothing. Gates belong to the protocol.
Intervals reuse run.py's: Student-t under 20 cases and the fixed-seed bootstrap above, Wilson for proportions.
"""

from __future__ import annotations

import json
from pathlib import Path

import run

BASELINE = "none"  # the arm every other arm is paired against
_NO_TWIN = object()


def reference_words(truth: dict) -> list[str]:
    """The case's reference as `run.score_case` reads it: every speech region, normalised, in order."""
    return [
        word
        for region in truth["regions"]
        if region["kind"] == "speech"
        for word in run.normalise(region["reference_text"]).split()
    ]


def hypothesis_words(segments: list[dict]) -> list[str]:
    ordered = sorted(segments, key=lambda s: (s["start"], s["end"]))
    return run.normalise(" ".join(s["text"] for s in ordered)).split()


def term_outcomes(reference: list[str], hypothesis: list[str], mentions: list[dict]) -> dict:
    """Hinted-term occurrences the transcript got wrong, and the error on every other reference word.

    A mention counts as right when each of its reference words aligns as an exact match. The other words'
    error is substitutions and deletions on the words outside every mention.
    """
    steps = run.align(reference, hypothesis)
    exact = {ref for op, ref, _ in steps if op == "="}
    inside = {i for m in mentions for i in range(m["first"], m["stop"])}
    missed = sum(1 for m in mentions if not all(i in exact for i in range(m["first"], m["stop"])))
    edits = sum(1 for op, ref, _ in steps if op in ("S", "D") and ref not in inside)
    return {"mentions": len(mentions), "missed": missed, "other_words": len(reference) - len(inside), "other_edits": edits}


def mentions_right(reference: list[str], hypothesis: list[str], mentions: list[dict]) -> set[str]:
    """The terms with at least one mention that the transcript spelled exactly."""
    exact = {ref for op, ref, _ in run.align(reference, hypothesis) if op == "="}
    return {m["term"] for m in mentions if all(i in exact for i in range(m["first"], m["stop"]))}


def _grams(words: list[str], terms: set[tuple[str, ...]]) -> dict[tuple[str, ...], int]:
    counts: dict[tuple[str, ...], int] = {}
    for length in {len(t) for t in terms}:
        for start in range(len(words) - length + 1):
            gram = tuple(words[start : start + length])
            if gram in terms:
                counts[gram] = counts.get(gram, 0) + 1
    return counts


def insertions(reference: list[str], hypothesis: list[str], pool: list[str]) -> int:
    """Unspoken pool terms in the transcript: per term, the occurrences beyond the reference's, summed."""
    terms = {tuple(run.normalise(term).split()) for term in pool} - {()}
    spoken, written = _grams(reference, terms), _grams(hypothesis, terms)
    return sum(max(0, count - spoken.get(term, 0)) for term, count in written.items())


def generation_limits(generation: list[dict]) -> dict[str, dict]:
    """Per language, the decoded windows and those that stopped at the engine's generation limit."""
    result: dict[str, dict] = {}
    for window in generation:
        entry = result.setdefault(window["language"] or "unknown", {"windows": 0, "reached": 0})
        entry["windows"] += 1
        entry["reached"] += int(window["limit"] is not None and window["generated"] >= window["limit"])
    return result


def window_changes(record: dict, baseline: dict | None) -> dict | None:
    """Window languages against the no-hints decode of the same case.

    Main windows (round 0) are the audio's own chunks, which no hint can move, so each must keep its
    language. Continuation windows start where the decode before stopped, so a different transcript moves
    them; their changes are reported, with the windows that have no twin in the baseline.
    """
    if baseline is None:
        return None
    twins = {(w["round"], w["seek"]): w["chosen"] for w in baseline.get("windows", [])}
    result = {part: {"compared": 0, "changed": 0, "unmatched": 0} for part in ("main", "continuation")}
    for window in record.get("windows", []):
        part = result["main" if window["round"] == 0 else "continuation"]
        twin = twins.get((window["round"], window["seek"]), _NO_TWIN)
        if twin is _NO_TWIN:
            part["unmatched"] += 1  # an engine whose windows follow the transcript (ONNX) leaves some main windows without a twin
            continue
        part["compared"] += 1
        part["changed"] += int(twin != window["chosen"])
    return result


def region_measures(truth: dict, record: dict, terms_language: str | None) -> dict:
    """Case WER and CER, the wrong-language share, and the CER of regions in a language other than the terms'."""
    scored = run.score_case(truth, record)
    cross = [r for r in scored["regions"] if r["kind"] == "speech" and r["language"] != terms_language]
    cross_chars = sum(r["ref_chars"] for r in cross)
    return {
        "wer": scored["metrics"]["wer"],
        "cer": scored["metrics"]["cer"],
        "wrong_language_share": scored["metrics"]["wrong_language_share"],
        "cross_language_cer": sum(r["char_edits"] for r in cross) / cross_chars if cross_chars else None,
    }


# ----------------------------------------------------------------------------------------- run files


def load_runs(paths: list[Path]) -> dict:
    """Merge the run files of one or more shards: decodes by (case, key), arm plans by case, vaults, headers."""
    merged: dict = {"headers": [], "decodes": {}, "arms": {}, "vaults": {}, "skips": {}}
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            kind = record["record"]
            if kind == "run":
                merged["headers"].append(record)
            elif kind == "decode":
                merged["decodes"][(record["case_id"], record["key"])] = record
            elif kind == "arms":
                merged["arms"][record["case_id"]] = record
            elif kind == "vault":
                merged["vaults"][record["id"]] = record
            elif kind == "skip":
                merged["skips"][(record["case_id"], record["arm"])] = record
    return merged


def case_rows(cases: list[run.Case], runs: dict) -> list[dict]:
    """One row per (case, arm) the runs planned. A decode that failed, or is missing, keeps its own status."""
    rows = []
    for case in cases:
        plan = runs["arms"].get(case.case_id)
        if plan is None:
            continue
        truth, hints = case.truth, case.truth["hints"]
        reference = reference_words(truth)
        baseline = runs["decodes"].get((case.case_id, "none"))
        baseline = baseline if baseline and baseline["status"] == "ok" else None
        pools = {"terms": [e["term"] for e in hints["terms"]] + hints["distractors"]}
        pools.update({pool: runs["vaults"][pool]["titles"] for arm in plan["arms"].values() if (pool := arm["pool"]) in runs["vaults"]})
        for arm, packed in plan["arms"].items():
            row = {
                "case_id": case.case_id, "engine": plan["engine"], "kind": hints["kind"], "category": case.category,
                "arm": arm, "key": packed["key"], "pool": packed["pool"],
                "packing": {
                    "total": packed["total"], "dropped": packed["dropped"],
                    "applied": [entry["source"] for entry in packed["applied"]],
                    "true_total": len(hints["terms"]), "true_missing": _true_missing(hints, packed),
                },
            }
            record = runs["decodes"].get((case.case_id, packed["key"]))
            if record is None:
                rows.append({**row, "status": "missing", "reason": None})
                continue
            if record["status"] != "ok":
                rows.append({**row, "status": "failed", "reason": record.get("error")})
                continue
            hypothesis = hypothesis_words(record["segments"])
            rows.append({
                **row,
                "status": "ok",
                "terms": term_outcomes(reference, hypothesis, hints["mentions"]),
                "insertions": {pool: insertions(reference, hypothesis, names) for pool, names in pools.items()},
                "generation": generation_limits(record.get("generation", [])),
                "windows": window_changes(record, baseline),
                "regions": region_measures(truth, record, hints["terms_language"]),
                "wall_seconds": record.get("wall_seconds"),
            })
        for (skipped, arm), skip in runs["skips"].items():  # a layer that could not run for this case stays visible
            if skipped == case.case_id:
                rows.append({"case_id": case.case_id, "engine": plan["engine"], "kind": hints["kind"], "arm": arm,
                             "status": "skipped", "reason": skip["reason"]})
    return rows


def _true_missing(hints: dict, packed: dict) -> int:
    """True terms that did not reach the prompt: the prior's misses, or the terms that packing cut."""
    applied = {entry["term"].casefold() for entry in packed["applied"]}
    return sum(1 for entry in hints["terms"] if entry["term"].casefold() not in applied)


# --------------------------------------------------------------------------------------- summaries


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _paired(rows: dict[str, dict], base: dict[str, dict], difference) -> dict:
    """Mean over cases of `difference(arm row, no-hints row)`, with run.py's case interval."""
    diffs = []
    for case_id, row in rows.items():
        value = difference(row, base[case_id]) if case_id in base else None
        if value is not None:
            diffs.append(value)
    return run.case_interval(diffs)


def _gap(measure):
    """The difference of a per-row measure between an arm row and its no-hints row; None when either is unknown."""

    def difference(row: dict, base: dict) -> float | None:
        mine, theirs = measure(row), measure(base)
        return None if mine is None or theirs is None else mine - theirs

    return difference


def summarise(rows: list[dict]) -> dict:
    """Per engine, kind and arm: counts, pooled proportions with Wilson intervals, and paired differences."""
    groups: dict[tuple, dict[str, dict]] = {}
    for row in rows:
        if row["status"] == "ok":
            groups.setdefault((row["engine"], row["kind"], row["arm"]), {})[row["case_id"]] = row
    summary: dict = {}
    for (engine, kind, arm), by_case in sorted(groups.items()):
        base = groups.get((engine, kind, BASELINE), {})
        ok = list(by_case.values())
        terms = {name: sum(r["terms"][name] for r in ok) for name in ("mentions", "missed", "other_words", "other_edits")}
        generation: dict[str, dict] = {}
        for r in ok:
            for language, entry in r["generation"].items():
                total = generation.setdefault(language, {"windows": 0, "reached": 0})
                total["windows"] += entry["windows"]
                total["reached"] += entry["reached"]
        windows = {part: {"compared": 0, "changed": 0, "unmatched": 0} for part in ("main", "continuation")}
        for r in ok:
            for part, counts in (r["windows"] or {}).items():
                for name, value in counts.items():
                    windows[part][name] += value
        summary.setdefault(engine, {}).setdefault(kind, {})[arm] = {
            "cases": len(ok),
            "term_error": {**run.wilson_interval(terms["missed"], terms["mentions"]), "mentions": terms["mentions"]},
            "other_error": run.wilson_interval(terms["other_edits"], terms["other_words"]),
            "term_error_vs_none": _paired(by_case, base, _gap(lambda r: _rate(r["terms"]["missed"], r["terms"]["mentions"]))),
            "other_error_vs_none": _paired(by_case, base, _gap(lambda r: _rate(r["terms"]["other_edits"], r["terms"]["other_words"]))),
            # Each row counts over its own pool (a vault's catalogue differs per case); its no-hints twin counts over the same one.
            "insertions": {
                "total": sum(r["insertions"][r["pool"]] for r in ok),
                "vs_none": _paired(by_case, base, lambda r, b: r["insertions"][r["pool"]] - b["insertions"][r["pool"]]),
            },
            "wrong_language_share_vs_none": _paired(by_case, base, _gap(lambda r: r["regions"]["wrong_language_share"])),
            "cross_language_cer_vs_none": _paired(by_case, base, _gap(lambda r: r["regions"]["cross_language_cer"])),
            "generation_limit": generation,
            "main_windows": {**windows["main"], **run.wilson_interval(windows["main"]["changed"], windows["main"]["compared"])},
            "continuation_windows": windows["continuation"],
            "packing": {
                "true_terms": sum(r["packing"]["true_total"] for r in ok),
                "true_missing": sum(r["packing"]["true_missing"] for r in ok),
                "applied": sum(len(r["packing"]["applied"]) for r in ok),
                "dropped": sum(r["packing"]["dropped"] for r in ok),
            },
        }
    return summary


def states(rows: list[dict]) -> dict:
    """Rows that are not scored, by state: a failed or missing decode is visible, never zero."""
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return counts
