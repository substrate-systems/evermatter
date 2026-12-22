"""Compares the counts of a pull request's head with those of its base and of the anchor, and decides.

Nothing here runs the product. `compare` turns the counts into ratios and names. Only those leave the run, because its
log and its report are public. The pull request body holds what its author states:

    Core work: <why the work rose by 2% to 10%>
    Core work approval: <case> <what the owner allows> <date of the approval, YYYY-MM-DD>

An approval allows only what it names. Each failure prints the line to ask for.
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
CREEP = 1.20  # so does more than this over the anchor, however small each step was
ADDED = 1.005  # what a count can tell: a head this near its base added nothing
GROWTH = 1.05  # the work on the large vault may rise by this much, and by this much more than on the small one
SIZES = {"small": 500, "large": 2000}  # the pages of each vault
PASS = 0.5  # steps for each added page: a loop over the pages takes at least one
AGREE = 5  # a case is settled when this many of its counts agree
WALKED_ROWS = 10  # a walk of a smaller table is a look at settings, not at the vault
ENGINE = ":engine"  # follows the name of a case that the read engine served
ANCHOR = "anchor"  # stands for the case in an approval of the anchor itself
_REASON = re.compile(r"^\s*Core work:[ \t]*(\S.{9,})$", re.M | re.I)
_APPROVAL = re.compile(r"^\s*Core work approval:[ \t]*(\S+)[ \t]+(\S+)[ \t]+(\d{4}-\d{2}-\d{2})\s*$", re.M | re.I)
_RATIO = re.compile(r"(\d+(?:\.\d+)?)x:")

Sizes = Mapping[str, Mapping[str, Any]]  # size, row
Counted = Mapping[str, Sizes]  # case, sizes


@dataclass
class Verdict:
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# -- counts to ratios -------------------------------------------------------------------------------------------


def _count(sizes: Sizes | None, size: str) -> int | None:
    return ((sizes or {}).get(size) or {}).get("count")


def _over(head: Sizes | None, other: Sizes | None) -> dict[str, float]:
    pairs = {size: (_count(head, size), _count(other, size)) for size in SIZES}
    return {size: round(new / old, 4) for size, (new, old) in pairs.items() if new and old}


def _growth(sizes: Sizes | None) -> float | None:
    small, large = (_count(sizes, size) for size in SIZES)
    return round(large / small, 4) if small and large else None


def _spread(row: Mapping[str, Any]) -> float | None:
    counts = row.get("counts") or []
    return round(max(counts) / min(counts), 3) if len(counts) >= AGREE else None


def _more_walks(base: Sizes, head: Sizes) -> list[str]:
    """The tables that the head walks from end to end more often than the base does."""
    more = set()
    for size in {*base} & {*head}:
        before, after = (arm[size].get("scans") or {} for arm in (base, head))
        more |= {table for table, scan in after.items()
                 if scan["rows"] >= WALKED_ROWS and scan["walks"] > before.get(table, {"walks": 0})["walks"]}
    return sorted(more)


def _more_passes(base: Sizes, head: Sizes) -> list[str]:
    """The functions that do more for each page than at the base, however small their share of the call is.

    A function that was moved or renamed takes its work away from its old place, so only a rise of the whole counts.
    """
    if not {*SIZES} <= {*base} & {*head}:
        return []
    least = PASS * (SIZES["large"] - SIZES["small"])
    before, after = ({size: arm[size].get("places") or {} for size in SIZES} for arm in (base, head))
    changed = {}
    for place in {place for arm in (before, after) for steps in arm.values() for place in steps}:
        was, now = (arm["large"].get(place, 0) - arm["small"].get(place, 0) for arm in (before, after))
        if abs(now - was) >= least:
            changed[place] = now - was
    return sorted(place for place, rise in changed.items() if rise > 0) if sum(changed.values()) >= least else []


def _alike(held: Sizes | None, new: Sizes) -> Sizes:
    """The anchor's rows that a head can be compared with. An anchor that refused what the head serves did other work."""
    return {size: row for size, row in (held or {}).items() if row.get("refused") == (new.get(size) or {}).get("refused")}


def compare(base: Counted, head: Counted, anchor: Counted) -> dict[str, dict[str, Any]]:
    """What may be published of each case: ratios over the base and over the anchor, and names. No count is in it."""
    compared = {}
    for case in sorted({*base, *head}):
        old, new = base.get(case), head.get(case) or {}
        held = _alike(anchor.get(case), new)
        over_anchor = _over(new, held)
        compared[case] = {
            "new": old is None,
            "gone": sorted(set(old or {}) - set(new)),  # the engine serves the case at the base only
            "over_base": _over(new, old), "over_anchor": {"base": _over(old, held), "head": over_anchor},
            "unanchored": sorted({size for size in new if _count(new, size)} - {*over_anchor}) if anchor else [],
            "growth": {"base": _growth(old), "head": _growth(new)},
            "walks": _more_walks(old or {}, new), "passes": _more_passes(old or {}, new),
            "unsettled": {"base": sorted(size for size, row in (old or {}).items() if row.get("count") is None),
                          "head": {size: _spread(row) for size, row in new.items() if row.get("count") is None}},
        }
    return compared


def risen(anchor: Counted, following: Counted) -> dict[str, float | None]:
    """The cases that get more room when ``following`` becomes the anchor: times the work, or None without a count."""
    found: dict[str, float | None] = {}
    for case, sizes in anchor.items():
        for size, held in sizes.items():
            new = (following.get(case) or {}).get(size) or {}
            if held["count"] is None or (held.get("refused") and new.get("count") and not new.get("refused")):
                continue  # the old anchor held nothing that a head could be compared with
            if new.get("count") is None or new.get("refused") != held.get("refused"):
                found[case] = None
            elif found.get(case, 1.0) is not None and new["count"] / held["count"] > max(ADDED, found.get(case, 1.0)):
                found[case] = round(new["count"] / held["count"], 4)
    return found


def lower(first: Mapping[str, Any] | None, second: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """The row with the lower settled count, and the least that each function did. A background pass can only add."""
    if not first or not second:
        return first or second
    settled = [row for row in (first, second) if row.get("count") is not None]
    ones, others = first.get("places") or {}, second.get("places") or {}
    return {**min(settled, key=lambda row: row["count"], default=first),
            "places": {place: min(steps, others[place]) for place, steps in ones.items() if place in others}}


# -- the decision -----------------------------------------------------------------------------------------------


def _parts(what: str) -> set[str]:
    kind, _, names = what.partition(":")
    return {f"{kind.lower()}:{name}" for name in names.split(",")}


def approvals(body: str, today: date) -> dict[str, set[str]]:
    """What the owner's approvals in a body allow for each case. One with a future or impossible date allows nothing."""
    found: dict[str, set[str]] = {}
    for case, what, day in _APPROVAL.findall(body):
        try:
            if date.fromisoformat(day) <= today:
                found.setdefault(case, set()).update(_parts(what))
        except ValueError:
            continue
    return found


def _line(case: str, what: str) -> str:
    return f"`Core work approval: {case} {what} <date>`"


def _worst(row: Mapping[str, Any]) -> float:
    return max((1.0, *row["over_base"].values(), *row["over_anchor"]["head"].values()))


def _rises(row: Mapping[str, Any]) -> list[str]:
    """The rises that a reason does not cover."""
    found = []
    for size, rise in row["over_base"].items():
        if rise > LOUD:
            found.append(f"{rise:.2f} times the base's work on the {size} vault")
        elif rise > ADDED and size in row["unanchored"]:
            found.append(f"{rise - 1:.1%} more work than the base on the {size} vault, and the anchor has no count that bounds this case")
    for size, rise in row["over_anchor"]["head"].items():
        # A base above the limit got there by an approval. It must not hold up a pull request that adds nothing.
        above = row["over_anchor"]["base"].get(size, 1.0) > CREEP
        if rise > CREEP and row["over_base"].get(size, math.inf) > (ADDED if above else 1.0):
            found.append(f"{rise:.2f} times the work of the anchor on the {size} vault, which small rises reach together")
    return found


def _demands(row: Mapping[str, Any]) -> list[tuple[str, str]]:
    """What only the owner can allow: what is wrong, and what their line has to name."""
    found = []
    if row["gone"]:
        return [(f"the engine no longer serves this case on the {' and the '.join(row['gone'])} vault, so Python answers it", "removed")]
    if rises := _rises(row):
        # Rounded up to the next 0.05 with a margin, so that the noise of the next count stays inside it.
        found.append(("; ".join(rises), f"{math.ceil((_worst(row) + 0.01) * 20) / 20:.2f}x"))
    before, after = row["growth"]["base"], row["growth"]["head"]
    # A noisy count of the base's small vault moves the growth too, so the work on the large vault must have risen itself.
    if before and after and after > before * GROWTH and row["over_base"]["large"] > GROWTH:
        found.append((f"its work grows {after:.2f} times from the small vault to the large one, and {before:.2f} times at the base", "growth"))
    if row["passes"]:
        found.append((f"it does more for each page of the vault, in {', '.join(row['passes'])}", f"pass:{','.join(row['passes'])}"))
    if row["walks"]:
        found.append((f"its queries walk a whole table more often: {', '.join(row['walks'])}", f"walk:{','.join(row['walks'])}"))
    for size, spread in row["unsettled"]["head"].items():
        if size not in row["unsettled"]["base"]:
            seen = "too few calls gave the reply of a normal call" if spread is None else f"the highest is {spread:.3f} times the lowest"
            found.append((f"its counts do not repeat on the {size} vault ({seen}), so look in the changed code for a wait, a timed poll "
                          "or a time budget", "unsteady"))
    return found


def judge_case(case: str, row: Mapping[str, Any], reason: bool, approved: set[str]) -> Verdict:
    verdict = Verdict()
    allowed = max((float(ratio[1]) for part in approved if (ratio := _RATIO.fullmatch(part))), default=0.0)
    refused = []
    for said, what in _demands(row):
        if _parts(what) <= approved or (_RATIO.fullmatch(f"{what}:") and _worst(row) <= allowed):
            verdict.notes.append(f"{case}: {said}. The owner allows it.")
        else:
            refused.append((said, what))
    if refused:
        short = f" The approval in the body allows {allowed:.2f} times." if allowed else ""
        verdict.failures.append(
            f"{case}: {'; '.join(said for said, _ in refused)}.{short} Undo that, or ask the owner. With their approval, the pull request "
            f"body needs {' and '.join(dict.fromkeys(_line(case, what) for _, what in refused))}.")
    for size, rise in row["over_base"].items():
        if QUIET < rise <= LOUD:
            said = f"{case}: {rise - 1:.1%} more work than the base on the {size} vault"
            if reason or allowed:
                verdict.notes.append(f"{said}, with a stated reason.")
            else:
                verdict.failures.append(f"{said}. Do less work, or state why in the pull request body with a line `Core work: <reason>`.")
    for size in row["unsettled"]["base"]:
        same = size in row["unsettled"]["head"]
        verdict.notes.append(f"{case}: its count does not repeat at the base{' either' if same else ''}, so no ratio compares the head "
                             f"with the base on the {size} vault.")
    for size, rise in row["over_anchor"]["base"].items():
        if rise > CREEP:
            verdict.notes.append(f"{case}: the base already does {rise:.2f} times the work of the anchor on the {size} vault.")
    return verdict


def _judge_anchor(anchor: Mapping[str, Any] | None, following: Mapping[str, Any] | None, approved: set[str]) -> Verdict:
    verdict, wrong = Verdict(), []
    if anchor is None:
        verdict.notes.append("no release holds this check yet, so there is no anchor, and only the base bounds a rise.")
    elif not anchor["counted"]:
        wrong.append(f"the anchor {anchor['commit']} could not be counted, so small rises could add up unseen. Run the count again. When it fails "
                     "again, name another commit in benchmarks/core_work/anchor.txt")
    if following is not None and not following["counted"]:
        verdict.failures.append(f"the new anchor {following['commit']} could not be counted. Name another commit in benchmarks/core_work/anchor.txt.")
    elif following is not None and following["risen"]:
        more = ", ".join(f"{case} ({'no count' if rise is None else f'{rise:.2f} times'})" for case, rise in sorted(following["risen"].items()))
        wrong.append(f"the new anchor {following['commit']} gives these cases more room than the old one: {more}")
    commit = (following or anchor or {}).get("commit")
    if wrong and f"{commit}:" in approved:
        verdict.notes += [f"{said}. The owner allows it." for said in wrong]
    elif wrong:
        verdict.failures.append(f"{'; '.join(wrong)}. Ask the owner. With their approval, the pull request body needs {_line(ANCHOR, commit)}.")
    return verdict


def judge(report: Mapping[str, Any], body: str, today: date, queue: bool = False) -> Verdict:
    """The verdict on one report. In a queue run ``body`` holds the bodies of several pull requests.

    Each of them stated its own small rises, so a queue run asks for no reason.
    """
    named, reason = approvals(body, today), queue or bool(_REASON.search(body))
    whole = _judge_anchor(report["anchor"], report["next_anchor"], named.get(ANCHOR, set()))
    for case, row in report["cases"].items():
        one = judge_case(case, row, reason, named.get(case, set()))
        whole.failures += one.failures
        whole.notes += one.notes
    for case in report["removed"]:
        if "removed:" not in named.get(case, ()):
            whole.failures.append(f"{case}: this pull request removes the case. Put it back, or name the owner's approval in the body: "
                                  f"{_line(case, 'removed')}.")
    missing = report["missing"]
    for name in sorted({*missing["head"]} - {*missing["base"]}):
        whole.failures.append(f"{name}: a new sub-second command has no case. Add one to benchmarks/read_conformance/public_cases.jsonl.")
    if missing["head"]:
        whole.notes.append(f"{len(missing['head'])} sub-second commands have no case: {', '.join(sorted(missing['head']))}.")
    if unanchored := sorted(case for case, row in report["cases"].items() if row["unanchored"]):
        whole.notes.append(f"the anchor has no count for: {', '.join(unanchored)}. These may not add work until benchmarks/core_work/anchor.txt "
                           "names a commit that serves them.")
    if report["unserved"]:
        whole.notes.append(f"the engine serves no case of: {', '.join(report['unserved'])}. Nothing counts its work there.")
    whole.notes += [f"no query plan for `{shape}`: {why}" for shape, why in sorted(report["unplanned"].items())]
    return whole


def doubtful(base: Counted, head: Counted, anchor: Counted) -> list[str]:
    """The cases that would fail, need a reason or have no settled count. The gate counts them again before it says so."""
    return [case for case, row in compare(base, head, anchor).items()
            if row["unsettled"]["base"] or judge_case(case, row, False, set()).failures]
