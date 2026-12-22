"""Compares the counts of a pull request's head with those of its base and of the last release, and decides.

Nothing here runs the product. `compare` turns the counts into ratios. Only the ratios leave the run, because its log
and its report are public. The pull request body holds what its author states:

    Core work: <why the work rose by 2% to 10%>
    Core work approval: <case> <most work that the owner allows, as 1.25x> <date of the approval, YYYY-MM-DD>
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

QUIET = 1.02  # more work than this over the base needs a stated reason
LOUD = 1.10  # more work than this over the base needs the owner
CREEP = 1.20  # so does more than this over the last release, however small each step was
ADDED = 1.01  # a head this near its base did not add the work that an earlier pull request brought
GROWTH = 1.05  # the work on the large vault may rise by this much, and by this much more than on the small one
SIZES = ("small", "large")
WALKED_ROWS = 10  # a walk of a smaller table is a look at settings, not at the vault
ENGINE = ":engine"  # follows the name of a case that the read engine served
_REASON = re.compile(r"^\s*Core work:[ \t]*(\S.{9,})$", re.M | re.I)
_APPROVAL = re.compile(r"^\s*Core work approval:[ \t]*(\S+)[ \t]+(\d+(?:\.\d+)?x|removed)[ \t]+(\d{4}-\d{2}-\d{2})\s*$", re.M | re.I)

Counted = Mapping[str, Mapping[str, Mapping[str, Any]]]  # case, size, row


@dataclass
class Verdict:
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# -- counts to ratios -------------------------------------------------------------------------------------------


def _count(sizes: Mapping[str, Any] | None, size: str) -> int | None:
    return ((sizes or {}).get(size) or {}).get("count")


def _over(head: Mapping[str, Any] | None, other: Mapping[str, Any] | None) -> dict[str, float]:
    pairs = {size: (_count(head, size), _count(other, size)) for size in SIZES}
    return {size: round(new / old, 4) for size, (new, old) in pairs.items() if new and old}


def _growth(sizes: Mapping[str, Any] | None) -> float | None:
    small, large = (_count(sizes, size) for size in SIZES)
    return round(large / small, 4) if small and large else None


def _spread(row: Mapping[str, Any]) -> float | None:
    counts = row.get("counts") or []
    return round(max(counts) / min(counts), 2) if counts else None


def _new_walks(base: Mapping[str, Any], head: Mapping[str, Any]) -> list[str]:
    before, after = ({table for size in SIZES for table, scan in ((arm.get(size) or {}).get("scans") or {}).items()
                      if scan["rows"] >= WALKED_ROWS} for arm in (base, head))
    return sorted(after - before)


def compare(base: Counted, head: Counted, release: Counted) -> dict[str, dict[str, Any]]:
    """What may be published of each case: the head over the base and over the release, without any count."""
    compared = {}
    for case in sorted({*base, *head}):
        old, new = base.get(case), head.get(case) or {}
        compared[case] = {
            "new": old is None,
            "gone": sorted(set(old or {}) - set(new)),  # the engine serves the case at the base only
            "over_base": _over(new, old), "over_release": _over(new, release.get(case)),
            "growth": {"base": _growth(old), "head": _growth(new)},
            "new_walks": [] if old is None else _new_walks(old, new),
            "unsettled": {"base": sorted(size for size, row in (old or {}).items() if row.get("count") is None),
                          "head": {size: _spread(row) for size, row in new.items() if row.get("count") is None}},
        }
    return compared


def lower(first: Mapping[str, Any] | None, second: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """The row with the lower settled count. A background pass can add to a count and cannot take from one."""
    settled = [row for row in (first, second) if row and row.get("count") is not None]
    return min(settled, key=lambda row: row["count"]) if settled else first or second


# -- the decision -----------------------------------------------------------------------------------------------


def approvals(body: str, today: date) -> dict[str, float | str]:
    """The owner's approvals that a body names: case to ratio, or to ``removed``. A future or impossible date is none."""
    found: dict[str, float | str] = {}
    for case, allowed, day in _APPROVAL.findall(body):
        try:
            if date.fromisoformat(day) <= today:
                found[case] = "removed" if allowed.lower() == "removed" else float(allowed[:-1])
        except ValueError:
            continue
    return found


def _worst(row: Mapping[str, Any]) -> float:
    return max((1.0, *row["over_base"].values(), *row["over_release"].values()))


def _approval_line(case: str, row: Mapping[str, Any]) -> str:
    # Rounded up to the next 0.05 with a margin, so that the noise of the next count stays inside it.
    return f"Core work approval: {case} {math.ceil((_worst(row) + 0.01) * 20) / 20:.2f}x <date>"


def _unsettled(case: str, row: Mapping[str, Any], verdict: Verdict) -> None:
    for size, spread in row["unsettled"]["head"].items():
        if size in row["unsettled"]["base"]:
            verdict.notes.append(f"{case}: its count does not repeat at the base either, so this run says nothing about the {size} vault.")
            continue
        seen = "no call gave the reply of a normal call" if spread is None else f"the highest is {spread:.2f} times the lowest"
        verdict.failures.append(f"{case}: its counts do not repeat on the {size} vault ({seen}). Look for a wait, a timed poll or a time "
                                "budget in the changed code, and make the call's work the same each time.")
    verdict.notes += [f"{case}: the base has no settled count on the {size} vault, so nothing compared the head with it."
                      for size in row["unsettled"]["base"] if size not in row["unsettled"]["head"]]


def judge_case(case: str, row: Mapping[str, Any], release: str | None, reason: bool, approved: float | str | None) -> Verdict:
    verdict = Verdict()
    if row["gone"]:
        if approved != "removed":
            verdict.failures.append(
                f"{case}: the engine no longer serves this case on the {' and the '.join(row['gone'])} vault, so Python answers it. Serve it, "
                f"or name the owner's approval in the pull request body: `Core work approval: {case} removed <date>`.")
        return verdict
    _unsettled(case, row, verdict)
    found, explained = [], []
    for size, rise in row["over_base"].items():
        if rise > LOUD:
            found.append(f"{rise:.2f} times the base's work on the {size} vault")
        elif rise > QUIET:
            explained.append(f"{case}: {rise - 1:.1%} more work than the base on the {size} vault")
    if max(row["over_base"].values(), default=1.0) > ADDED:
        found += [f"{rise:.2f} times the work of {release}, the last release, on the {size} vault, in several steps"
                  for size, rise in row["over_release"].items() if rise > CREEP and row["over_base"].get(size, 1.0) <= LOUD]
    found += [f"a query now walks the whole table {table}" for table in row["new_walks"]]
    before, after = row["growth"]["base"], row["growth"]["head"]
    # A noisy count of the base's small vault moves the growth too, so the work on the large vault must have risen itself.
    if before and after and after > before * GROWTH and row["over_base"]["large"] > GROWTH:
        found.append(f"its work grows {after:.2f} times from the small vault to the large one, and {before:.2f} times at the base")
    if found and isinstance(approved, float) and _worst(row) <= approved:
        verdict.notes.append(f"{case}: {'; '.join(found)}. The owner allows {approved:.2f} times.")
    elif found:
        short = f" The approval in the body allows {approved:.2f} times." if isinstance(approved, float) else ""
        verdict.failures.append(f"{case}: {'; '.join(found)}.{short} Do less work, or ask the owner. With their approval, put this line in the "
                                f"pull request body: `{_approval_line(case, row)}`.")
    for rise in explained:
        if reason or isinstance(approved, float):
            verdict.notes.append(f"{rise}, with a stated reason.")
        else:
            verdict.failures.append(f"{rise}. Do less work, or state why in the pull request body with a line `Core work: <reason>`.")
    return verdict


def judge(report: Mapping[str, Any], body: str, today: date, queue: bool = False) -> Verdict:
    """The verdict on one report. In a queue run ``body`` holds the bodies of several pull requests.

    Each of them stated its own small rises, so a queue run asks for no reason.
    """
    named, reason, whole = approvals(body, today), queue or bool(_REASON.search(body)), Verdict()
    for case, row in report["cases"].items():
        one = judge_case(case, row, report["release"], reason, named.get(case))
        whole.failures += one.failures
        whole.notes += one.notes
    for case in report["removed"]:
        if named.get(case) != "removed":
            whole.failures.append(f"{case}: this pull request removes the case. Put it back, or name the owner's approval in the body: "
                                  f"`Core work approval: {case} removed <date>`.")
    missing = report["missing"]
    for name in sorted({*missing["head"]} - {*missing["base"]}):
        whole.failures.append(f"{name}: a new sub-second command has no case. Add one to benchmarks/read_conformance/public_cases.jsonl.")
    if missing["head"]:
        whole.notes.append(f"{len(missing['head'])} sub-second commands have no case: {', '.join(sorted(missing['head']))}.")
    if report["release"] is None:
        whole.notes.append("the last release could not be counted, so nothing compared the head with it.")
    if report["unserved"]:
        whole.notes.append(f"the engine serves no case of: {', '.join(report['unserved'])}. Nothing counts its work there.")
    whole.notes += [f"no query plan for `{shape}`: {why}" for shape, why in sorted(report["unplanned"].items())]
    return whole


def doubtful(base: Counted, head: Counted, release: Counted) -> list[str]:
    """The cases that would fail, need a reason or have no settled count. The gate counts them again before it says so."""
    return [case for case, row in compare(base, head, release).items()
            if row["unsettled"]["base"] or judge_case(case, row, "the release", False, None).failures]
