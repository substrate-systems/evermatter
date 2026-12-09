"""Scoring of the language map probe (`run.py map-score`): every kill part per device class, map and setting.

The parts, their cases and thresholds are data (`map-parts.json`). A part's state is "pass", "fail",
"incomplete" (cases or records missing, so a count would mislead) or "untested" (no case of it was given).
Every case a part expects and the run lacks counts as failing, with its id.
"""

from __future__ import annotations

import math
import statistics

DEVICE_CLASS = {"cuda": "gpu", "cpu": "cpu"}  # the run header's --device choices; each is one class of the kill rule


def speech_regions(truth: dict) -> list[dict]:
    return [region for region in truth["regions"] if region["kind"] == "speech"]


def truth_languages(truth: dict) -> set[str]:
    if "languages" in truth:  # ASCEND: the utterance's label, no time per language
        return set(truth["languages"])
    return {region["language"] for region in speech_regions(truth)}


def blocks(truth: dict) -> list[dict]:
    """Maximal stretches of consecutive speech regions in one language: {start, end, language}."""
    out: list[dict] = []
    for region in speech_regions(truth):
        if out and out[-1]["language"] == region["language"]:
            out[-1]["end"] = region["end"]
        else:
            out.append({"start": region["start"], "end": region["end"], "language": region["language"]})
    return out


def host_language(truth: dict) -> str:
    """The language with the most truth speech; on a tie, the one heard first."""
    totals: dict[str, float] = {}
    for region in speech_regions(truth):
        totals[region["language"]] = totals.get(region["language"], 0.0) + region["end"] - region["start"]
    order = [region["language"] for region in speech_regions(truth)]
    return max(totals, key=lambda language: (totals[language], -order.index(language)))


def coverage(timeline: list[dict], start: float, end: float, language: str) -> float:
    """The share of [start, end] that the map's timeline gives to `language`."""
    if end <= start:
        return 0.0
    held = sum(max(0.0, min(end, seg["end"]) - max(start, seg["start"]))
               for seg in timeline if seg["language"] == language)
    return held / (end - start)


def transitions(timeline: list[dict]) -> list[tuple[float, str, str]]:
    """Every place the map changes language: (time, language before, language after)."""
    return [(right["start"], left["language"], right["language"])
            for left, right in zip(timeline, timeline[1:], strict=False) if left["language"] != right["language"]]


# --------------------------------------------------------------------------------- case checks


def one_language_ok(record: dict, truth: dict, exempt: bool) -> bool:
    """Part 1: the map holds exactly the truth language; an exempt case need only hold one language."""
    languages = set(record["languages"])
    return len(languages) == 1 if exempt else languages == truth_languages(truth)


def passages_ok(record: dict, truth: dict, share: float) -> bool:
    """Part 2: every block outside the host language is at least `share` under its own name."""
    host = host_language(truth)
    passages = [block for block in blocks(truth) if block["language"] != host]
    return bool(passages) and all(
        coverage(record["timeline"], block["start"], block["end"], block["language"]) >= share for block in passages)


def every_block_ok(record: dict, truth: dict, share: float) -> bool:
    """Part 3: every truth block is at least `share` under its own name, and no language outside the truth."""
    return set(record["languages"]) <= truth_languages(truth) and all(
        coverage(record["timeline"], block["start"], block["end"], block["language"]) >= share
        for block in blocks(truth))


def keyed_ok(record: dict, truth: dict, seconds: float) -> bool:
    """Part 5: each switch of the key has a map change between the same two languages within `seconds`,
    and the map holds no language the key lacks."""
    if not set(record["languages"]) <= truth_languages(truth):
        return False
    changes = transitions(record["timeline"])
    for left, right in zip(blocks(truth), blocks(truth)[1:], strict=False):
        if not any(before == left["language"] and after == right["language"] and abs(at - right["start"]) <= seconds
                   for at, before, after in changes):
            return False
    return True


# ------------------------------------------------------------------------------------- parts


def count_part(cases: dict, records: dict, expected: int | None, required_share: float | None, check) -> dict:
    """One form's count: `cases` maps id -> truth, `records` id -> ok map record. Missing records fail.

    `required_share` is the share of the form's cases that must pass (None: all); `expected` is the case count
    a part that lists case ids must find, so a short build reads incomplete instead of passing on fewer cases.
    """
    failing, missing = [], []
    for case_id, truth in sorted(cases.items()):
        record = records.get(case_id)
        if record is None:
            missing.append(case_id)
        elif not check(case_id, record, truth):
            failing.append(case_id)
    found = len(cases)
    passed = found - len(failing) - len(missing)
    required = None if required_share is None else math.ceil(required_share * found)
    if found == 0:
        state = "untested"
    elif expected is not None and found != expected:
        state = "incomplete"
    elif required is None:
        state = "pass" if passed == found else "fail"
    else:
        state = "pass" if passed >= required else "fail"
    return {"state": state, "expected": expected, "found": found, "passed": passed, "required": required,
            "failing": failing, "missing_records": missing}


def combine(forms: dict[str, dict]) -> str:
    """A part passes only when every form passes; a missing or short form makes it incomplete."""
    states = {body["state"] for body in forms.values()}
    if states == {"pass"}:
        return "pass"
    if "fail" in states:
        return "fail"
    if states == {"untested"}:
        return "untested"
    return "incomplete"


def score_group(group: dict, cases_by_form: dict, parts: dict, baseline: dict | None) -> dict:
    """Every part and report for one (device class, map, setting).

    `group["records"]` maps (form, case id) -> the ok record; `cases_by_form` maps form -> case id -> (category, truth).
    `baseline` holds the class's baseline: case key -> {"wall": seconds, "peak": MiB or None}, or None when absent.
    """
    records = group["records"]
    result: dict = {"parts": {}, "reports": {}}
    spec = parts["parts"]

    def form_cases(selector: dict, form: str) -> dict:
        categories, ids = set(selector.get("categories", [])), set(selector.get("case_ids", []))
        return {case_id: truth for case_id, (category, truth) in cases_by_form.get(form, {}).items()
                if category in categories or case_id in ids}

    def form_records(form: str) -> dict:
        return {case_id: record for (record_form, case_id), record in records.items() if record_form == form}

    checks = {
        "1": lambda case_id, record, truth: one_language_ok(record, truth, case_id in spec["1"].get("name_exempt", {})),
        "2": lambda case_id, record, truth: passages_ok(record, truth, spec["2"]["coverage"]),
        "3": lambda case_id, record, truth: every_block_ok(record, truth, spec["3"]["coverage"]),
    }
    for number, check in checks.items():
        listed = spec[number].get("case_ids")
        forms = {form: count_part(form_cases(spec[number], form), form_records(form),
                                  len(listed) if listed else None, spec[number].get("required_share"), check)
                 for form in parts["forms"]}
        result["parts"][number] = {"name": spec[number]["name"], "state": combine(forms), "forms": forms}

    keyed = {case_id: truth for form in cases_by_form for case_id, truth in form_cases(spec["5"], form).items()}
    keyed_records = {case_id: record for (_, case_id), record in records.items() if case_id in keyed}
    body = count_part(keyed, keyed_records, None, None,
                      lambda case_id, record, truth: keyed_ok(record, truth, spec["5"]["boundary_seconds"]))
    result["parts"]["5"] = {"name": spec["5"]["name"], **body}

    result["parts"]["4"] = cost_part(records, baseline, spec["4"], group["device_class"])
    result["reports"] = reports(records, cases_by_form, parts)
    return result


def cost_part(records: dict, baseline: dict | None, spec: dict, device_class: str) -> dict:
    """Part 4: the map's screen, naming, boundary and own seconds against the baseline's wall time on the same
    cases; on the GPU class also the A0 decode's peak after the map against the baseline's peak."""
    out = {"name": spec["name"], "baseline_arm": None, "cost_share_limit": spec["cost_share"]}
    if baseline is None:
        return {**out, "state": "untested", "reason": "no baseline run of this device class was given"}
    out["baseline_arm"] = baseline["arm"]
    cases = baseline["cases"]
    missing = sorted(f"{form}/{case_id}" for form, case_id in cases if (form, case_id) not in records)
    phases = ("screen", "naming", "boundary", "map")
    paired = [(records[key], cases[key]) for key in sorted(cases) if key in records]
    cost = {phase: sum(record["wall"][phase] for record, _ in paired) for phase in phases}
    spent = sum(cost.values())
    wall = sum(timing["wall"] for _, timing in paired)
    out.update(cases=len(cases), paired=len(paired), missing_records=missing,
               seconds={phase: round(value, 3) for phase, value in cost.items()},
               vad_seconds_not_counted=round(sum(record["wall"]["vad"] for record, _ in paired), 3),
               baseline_wall_seconds=round(wall, 3), cost_share=round(spent / wall, 4) if wall else None)
    share_ok = wall > 0 and spent / wall <= spec["cost_share"]
    if device_class == "gpu":
        after = [record["gpu"]["a0_peak_mib"] for record, _ in paired
                 if record.get("gpu") and record["gpu"].get("a0_peak_mib") is not None]
        before = [timing["peak"] for _, timing in paired if timing["peak"] is not None]
        out["a0_peak_after_map_mib"] = max(after) if after else None
        out["a0_peak_baseline_mib"] = max(before) if before else None
        if len(after) != len(paired) or not before:
            out.update(state="incomplete", reason="the A0 peak after the map (map --a0-peak) or the baseline's peak "
                                                  "is missing for some cases")
            return out
        peak_ok = max(after) <= max(before)
    else:
        peak_ok = True
    if missing:
        out.update(state="incomplete", reason=f"{len(missing)} baseline cases have no map record")
    else:
        out["state"] = "pass" if share_ok and peak_ok else "fail"
    return out


# ------------------------------------------------------------------------------------ reports


def _spread(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "mean": None, "median": None, "max": None}
    return {"n": len(values), "mean": round(statistics.fmean(values), 3), "median": round(statistics.median(values), 3),
            "max": round(max(values), 3)}


def length_bin(seconds: float, edges: list[float]) -> str:
    low = 0
    for edge in edges:
        if seconds < edge:
            return f"{low}-{edge}s"
        low = edge
    return f"{low}s+"


def reports(records: dict, cases_by_form: dict, parts: dict) -> dict:
    """The non-gating reports: boundary error on trimmed switches, wrong-side share of trimmed passages, parts 1
    and 2 on the report categories, ASCEND, and the detection passes a one-language map saves."""
    spec, wanted = parts["parts"], parts["reports"]
    errors, missed, wrong_side = [], 0, []
    for case_id, (category, truth) in cases_by_form.get("trimmed", {}).items():
        record = records.get(("trimmed", case_id))
        if record is None or "regions" not in truth:
            continue
        changes = transitions(record["timeline"])
        for left, right in zip(blocks(truth), blocks(truth)[1:], strict=False):
            near = [abs(at - right["start"]) for at, before, after in changes
                    if before == left["language"] and after == right["language"]]
            if near:
                errors.append(min(near))
            else:
                missed += 1
        if category in spec["2"]["categories"]:
            host = host_language(truth)
            for block in blocks(truth):
                if block["language"] != host:
                    wrong_side.append(1 - coverage(record["timeline"], block["start"], block["end"], block["language"]))
    out: dict = {"trimmed_switch_boundary_error_seconds": {**_spread(errors), "switches_without_a_map_change": missed},
                 "trimmed_passage_wrong_side_share": _spread(wrong_side)}

    by_category: dict = {}
    for form in parts["forms"]:
        for case_id, (category, truth) in cases_by_form.get(form, {}).items():
            if category not in wanted["categories"]:
                continue
            row = by_category.setdefault(category, {}).setdefault(form, {"cases": 0, "records": 0, "part1_rule": 0,
                                                                         "part2_rule": 0})
            row["cases"] += 1
            record = records.get((form, case_id))
            if record is None:
                continue
            row["records"] += 1
            row["part1_rule"] += set(record["languages"]) == truth_languages(truth)
            row["part2_rule"] += passages_ok(record, truth, spec["2"]["coverage"])
    out["categories"] = by_category

    ascend: dict = {}
    for form_cases in cases_by_form.values():
        for case_id, (category, truth) in form_cases.items():
            if category not in wanted["ascend_categories"]:
                continue
            kind = "mixed" if len(truth_languages(truth)) > 1 else "single"
            row = ascend.setdefault(kind, {}).setdefault(length_bin(truth["duration_seconds"],
                                                                    wanted["length_edges_seconds"]),
                                                         {"cases": 0, "records": 0, "flagged": 0})
            row["cases"] += 1
            record = next((r for (_, cid), r in records.items() if cid == case_id), None)
            if record is None:
                continue
            row["records"] += 1
            languages = set(record["languages"])
            # single: a second language or a wrong name; mixed: both languages held
            row["flagged"] += languages != truth_languages(truth) if kind == "single" else truth_languages(truth) <= languages
    out["ascend"] = ascend

    one = sum(1 for record in records.values() if len(record["languages"]) == 1)
    out["detection_passes_saved"] = {"cases": len(records), "one_language_maps": one}
    return out


def verdict(groups: list[dict]) -> dict:
    """Per device class: the (map, setting) pairs that pass parts 1 to 4, those that pass all five, and the call."""
    out: dict = {}
    for group in groups:
        row = out.setdefault(group["device_class"], {"passing_1_to_4": [], "passing_all": [], "part5_untested": True})
        states = {number: body["state"] for number, body in group["parts"].items()}
        if states["5"] != "untested":
            row["part5_untested"] = False
        if all(states[number] == "pass" for number in ("1", "2", "3", "4")):
            row["passing_1_to_4"].append(f"{group['map']} {group['setting']}")
            if states["5"] == "pass":
                row["passing_all"].append(f"{group['map']} {group['setting']}")
    for row in out.values():
        if row["passing_all"]:
            row["call"] = "cleared"
        elif row["passing_1_to_4"] and row["part5_untested"]:
            row["call"] = "parts 1 to 4 pass; part 5 untested, so not cleared for the owner's recordings"
        elif row["passing_1_to_4"]:
            row["call"] = "dead: no setting that passes parts 1 to 4 also passes part 5"
        else:
            row["call"] = "dead: no map passes parts 1 to 4 at one setting (or a part is incomplete)"
    return out
