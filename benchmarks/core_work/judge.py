"""Decides whether a pull request adds work to a core command, from the counts of the base and of the head.

Nothing here runs the product. The report holds the counts, and the pull request body holds what its author states:

    Core work: <why the work rose by 2% to 10%>
    Core work approval: <case> <new ceiling> <date of the owner's approval, YYYY-MM-DD>

An approval names the ceiling that the pull request writes in `ceilings.json` for the larger vault.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

QUIET = 1.02  # more work than this needs a stated reason
LOUD = 1.10  # more work than this needs the owner
SIZES = ("small", "large")
CEILINGS = "benchmarks/core_work/ceilings.json"
WALKED_ROWS = 10  # a walk of a smaller table is a look at settings, not at the vault
_REASON = re.compile(r"^\s*Core work:[ \t]*(\S.{9,})$", re.M | re.I)
_APPROVAL = re.compile(r"^\s*Core work approval:[ \t]*(\S+)[ \t]+([\d,]+|removed)[ \t]+(\d{4}-\d{2}-\d{2})\s*$", re.M | re.I)


@dataclass
class Verdict:
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def approvals(body: str, today: date) -> dict[str, int | str]:
    """The owner's approvals that a body names: case to ceiling, or to ``removed``. A future or impossible date is none."""
    found: dict[str, int | str] = {}
    for case, ceiling, day in _APPROVAL.findall(body):
        try:
            if date.fromisoformat(day) <= today:
                found[case] = "removed" if ceiling.lower() == "removed" else int(ceiling.replace(",", ""))
        except ValueError:
            continue
    return found


def _walks(row: Mapping[str, Any] | None) -> dict[str, int]:
    return {table: scan["walks"] for table, scan in ((row or {}).get("scans") or {}).items() if scan["rows"] >= WALKED_ROWS}


def _new_walks(base: Mapping[str, Any], head: Mapping[str, Any]) -> list[str]:
    before = {table for size in SIZES for table in _walks(base.get(size))}
    return sorted({table for size in SIZES for table in _walks(head.get(size)) if table not in before})


def _count(row: Mapping[str, Any] | None, size: str) -> int | None:
    return ((row or {}).get(size) or {}).get("count")


def _ask(case: str, ceiling: int) -> str:
    return (f"Do less work, or ask the owner: with their approval, set the ceiling in {CEILINGS} and add the line "
            f"`Core work approval: {case} {ceiling} <date>` to the pull request body.")


def _raised(old: Mapping[str, Any], new: Mapping[str, Any] | None) -> list[str]:
    """What the head's limits allow beyond the base's."""
    if new is None:
        return ["its limits are gone"]
    return [f"{name} {old[name]} -> {new.get(name)}" for name in (*SIZES, "growth")
            if new.get(name) is None or new[name] > old[name]]


def judge_case(case: str, base: Mapping[str, Any] | None, head: Mapping[str, Any], old: Mapping[str, Any] | None,
               new: Mapping[str, Any] | None, reason: bool, approval: int | str | None, queue: bool) -> Verdict:
    verdict = Verdict()
    fail = verdict.failures.append
    counts = {size: _count(head, size) for size in SIZES}
    proposed = round(max(counts["large"] or 0, 1) * LOUD)
    approved = False
    if queue:
        old = new or old  # each pull request in the queue was judged when it entered, so its raised ceiling holds
    elif isinstance(approval, int):
        if new is not None and approval == new.get("large"):
            approved, old = True, new
        else:
            fail(f"{case}: the approval names the ceiling {approval}, and {CEILINGS} says {(new or {}).get('large')}. Make them agree.")
    if not queue and not approved and old is not None and (raised := _raised(old, new)):
        fail(f"{case}: this pull request loosens its limits ({'; '.join(raised)}). Only the owner does that. {_ask(case, (new or old)['large'])}")
    for size in SIZES:
        count, before = counts[size], _count(base, size)
        if count is None:
            seen = ((head.get(size) or {}).get("counts") or [])
            if not queue and base is not None and before is None:
                verdict.notes.append(f"{case}: its count does not repeat at the base either, so this run says nothing about it.")
            else:
                fail(f"{case}: its count does not repeat on the {size} vault ({', '.join(map(str, seen)) or 'no reply equal to the normal one'}). "
                     "Look for a wait, a timed poll or a time budget in the changed code, and make the call's work the same each time.")
            continue
        if old is not None and count > old[size]:
            fail(f"{case}: {count} steps on the {size} vault, over its ceiling of {old[size]}. {_ask(case, proposed)}")
        if before is None and base is not None and not queue:
            verdict.notes.append(f"{case}: the base has no settled count on the {size} vault, so only the limits of the case were checked.")
        if queue or before is None or approved:
            continue
        rise = count / before
        if rise > LOUD:
            fail(f"{case}: {rise - 1:.1%} more work on the {size} vault ({before} -> {count} steps). {_ask(case, proposed)}")
        elif rise > QUIET and not reason:
            fail(f"{case}: {rise - 1:.1%} more work on the {size} vault ({before} -> {count} steps). Do less work, or state why in the "
                 "pull request body with a line `Core work: <reason>`.")
        elif rise > QUIET:
            verdict.notes.append(f"{case}: {rise - 1:.1%} more work on the {size} vault ({before} -> {count} steps), with a stated reason.")
    if not queue and base is not None and not approved:
        for table in _new_walks(base, head):
            fail(f"{case}: a query now walks the whole table {table}. Give it an index, or keep the indexed query. {_ask(case, proposed)}")
    if old is not None and all(counts.values()) and counts["large"] / counts["small"] > old["growth"]:
        fail(f"{case}: its work grows {counts['large'] / counts['small']:.2f} times from the small vault to the large one "
             f"({counts['small']} -> {counts['large']} steps), and its bound is {old['growth']}. Bound the work by what the call returns, "
             "not by what the vault holds.")
    if old is None:
        verdict.notes.append(f"{case}: it has no ceiling yet.") if new is None or queue else None
        if base is None and new is None and not queue:
            fail(f"{case}: this pull request adds the case without a ceiling. Run `python -m core_work.gate arm` and commit {CEILINGS}.")
    return verdict


def judge(report: Mapping[str, Any], body: str | None, today: date) -> Verdict:
    """The verdict on one report. ``body`` is None for a queue run, which holds several pull requests and no body."""
    queue = body is None
    named = {} if queue else approvals(body, today)
    reason = bool(not queue and _REASON.search(body))
    base, head = report.get("base") or {}, report["head"]
    old, new = report["ceilings"]["base"], report["ceilings"]["head"]
    whole = Verdict()
    for case in sorted({*base, *head}):
        if case not in head:
            continue
        one = judge_case(case, base.get(case), head[case], old.get(case), new.get(case), reason, named.get(case), queue)
        whole.failures += one.failures
        whole.notes += one.notes
    if not queue:
        for case in report["removed"]:
            if named.get(case) != "removed":
                whole.failures.append(f"{case}: this pull request removes the case. Put it back, or name the owner's approval in the body: "
                                      f"`Core work approval: {case} removed <date>`.")
        for name in sorted({*report["missing"]["head"]} - {*report["missing"]["base"]}):
            whole.failures.append(f"{name}: a new sub-second command has no case. Add one to benchmarks/read_conformance/public_cases.jsonl.")
    whole.failures += report.get("errors") or []
    if report["missing"]["head"]:
        whole.notes.append(f"{len(report['missing']['head'])} sub-second commands have no case: {', '.join(sorted(report['missing']['head']))}.")
    whole.notes += [f"no query plan for `{shape}`: {why}" for shape, why in sorted((report.get("unplanned") or {}).items())]
    return whole


def doubtful(report: Mapping[str, Any]) -> list[str]:
    """The cases that would fail, need a reason or have no settled count. The gate counts them again before it says so."""
    base, head = report.get("base") or {}, report["head"]
    old, new = report["ceilings"]["base"], report["ceilings"]["head"]
    return [case for case in sorted(head)
            if any(_count(arm[case], size) is None for arm in (base, head) if case in arm for size in SIZES)
            or judge_case(case, base.get(case), head[case], old.get(case), old.get(case) or new.get(case), False, None, not base).failures]


def lower(first: Mapping[str, Any] | None, second: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """The row with the lower settled count. A background pass can add to a count and cannot take from one."""
    rows = [row for row in (first, second) if row and row.get("count") is not None]
    return min(rows, key=lambda row: row["count"]) if rows else first or second


def limits(rows: Mapping[str, Mapping[str, Any]], cases: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The limits that arm each case: 10% above its counts, and 5% above its growth."""
    armed = {}
    for case in cases:
        counts = {size: _count(rows[case], size) for size in SIZES}
        if all(counts.values()):
            growth = max(1.0, counts["large"] / counts["small"])
            armed[case] = {**{size: round(count * LOUD) for size, count in counts.items()}, "growth": round(growth * 1.05, 2)}
    return armed
