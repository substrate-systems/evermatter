"""How much of a unit's date is known, and when that makes a unit history.

The precisions are shipped pack data (`date-precisions.yaml`): the key of each, which unit date rows
accept it, and two closed attributes that this module implements, `grain` and `bound`. Code branches
on those two attributes and never on a key, so the vault overlay cannot add a precision.

`history_start` is the one rule for when an `until` makes a unit or edge history. Every reader that
decides an ended unit or edge calls it, so the readers cannot drift apart.
"""

from __future__ import annotations

import calendar
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cache

from .vocabulary import registry

PACK = "date-precisions.yaml"

#: The unit date rows that carry a precision: the unit language fixes them, with their precision rows.
# nosemgrep: ep-word-set -- the date rows of the unit language, fixed by its spec, not vocabulary.
DATE_ROWS = ("as_of", "until", "observed_at")
DATE_FIELDS = (*DATE_ROWS, *(f"{row}_precision" for row in DATE_ROWS))
#: How much of a date is known. Each is implemented in `history_start`.
# nosemgrep: ep-word-set -- the closed grains of an ISO calendar date, fixed by the calendar.
_GRAINS = frozenset({"day", "month", "year"})
#: Whether the date is the end itself or only a limit on it.
# nosemgrep: ep-word-set -- the two closed bounds this module's rule implements.
_BOUNDS = frozenset({"exact", "upper"})


@dataclass(frozen=True, slots=True)
class Precision:
    key: str
    grain: str
    bound: str
    applies_to: frozenset[str]
    default: bool


@cache
def precisions() -> Mapping[str, Precision]:
    """The shipped precisions by key. A malformed pack is a build defect, so this raises."""
    found: dict[str, Precision] = {}
    for entry in registry.pack_entries(PACK):
        grain, bound = entry.attributes.get("grain"), entry.attributes.get("bound")
        applies = entry.attributes.get("applies_to")
        if (
            grain not in _GRAINS or bound not in _BOUNDS
            or not isinstance(applies, list) or not applies or not set(applies) <= set(DATE_ROWS)
        ):
            raise RuntimeError(f"shipped pack {PACK}: {entry.key!r} needs a known grain, bound and rows")
        found[entry.key] = Precision(
            entry.key, grain, bound, frozenset(applies), entry.attributes.get("default") is True,
        )
    if sum(item.default for item in found.values()) != 1:
        raise RuntimeError(f"shipped pack {PACK}: exactly one precision is the default")
    return found


def default() -> Precision:
    """The precision of a date that names none."""
    return next(item for item in precisions().values() if item.default)


def accepts(row: str, value: object) -> bool:
    """Whether `value` is a precision that the unit date row `row` accepts."""
    found = precisions().get(value) if isinstance(value, str) else None
    return found is not None and row in found.applies_to


def keys_for(row: str) -> tuple[str, ...]:
    """The precisions that the unit date row `row` accepts, in pack order."""
    return tuple(item.key for item in precisions().values() if row in item.applies_to)


def effective(value: object) -> str:
    """The precision a reader applies: the written one, else the default; an unknown value is no precision."""
    return value if isinstance(value, str) and value in precisions() else default().key


def history_start(until: object, precision: object = None) -> date | None:
    """The first day on which an `until` of this precision makes a unit or edge history.

    None when `until` is not a date, or when no later day exists to begin it (the last day of the
    calendar). A precision that names a period starts history with the period, so a unit recorded
    as ending this year is history at once. An upper bound starts history on `until` itself.
    """
    try:
        ended = date.fromisoformat(str(until)[:10])
    except ValueError:
        return None
    found = precisions()[effective(precision)]
    if found.bound == "upper":
        return ended
    if found.grain == "year":
        return ended.replace(month=1, day=1)
    if found.grain == "month":
        return ended.replace(day=1)
    return None if ended == date.max else ended + timedelta(days=1)


def expected_date(row: str, value: object, precision: object) -> date | None:
    """The date a row that names a whole month or year should carry, or None when it names a day.

    A start or observation uses the first day of its period and an end (`until`) is the last, so a unit says
    "ended in 2021" with `until: 2021-12-31` and `until_precision: year`. The precision and the date
    still decide history as written; a reader that finds them apart warns the author with this date.
    """
    try:
        given = date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
    grain = precisions()[effective(precision)].grain
    if grain == "day":
        return None
    if row != "until":
        return given.replace(month=1, day=1) if grain == "year" else given.replace(day=1)
    month = 12 if grain == "year" else given.month
    return given.replace(month=month, day=calendar.monthrange(given.year, month)[1])


def interval_at(day: date, dates: Mapping[str, object], *, lifecycle: str | None) -> str:
    """Classify the stated interval, independent of any assessment of the assertion."""
    start, end = dates.get("as_of"), dates.get("until")
    start_precision, end_precision = dates.get("as_of_precision"), dates.get("until_precision")
    first = date.fromisoformat(str(start)) if start else None
    last = date.fromisoformat(str(end)) if end else None
    # A month can end on its first day or start on its last. Display anchors alone overstate coverage.
    if first:
        earliest = expected_date("as_of", first, start_precision) or first
        if day < earliest:
            return "outside"
        first = expected_date("until", first, start_precision) or first
    if last:
        latest = expected_date("until", last, end_precision) or last
        if day > latest:
            return "outside"
        if precisions()[effective(end_precision)].bound == "upper":
            return "indeterminate"
        last = expected_date("as_of", last, end_precision) or last
    if not first or day < first or (last and day > last):
        return "indeterminate"
    from .lifecycle_statuses import Classification

    status = Classification(lifecycle)
    if lifecycle is not None and (status.live or (last and status.historical)):
        return "applicable"
    return "indeterminate"


def is_history(until: object, precision: object, today: date) -> bool:
    """Whether a unit or edge that ends at `until`, to `precision`, is history on `today`."""
    start = history_start(until, precision)
    return start is not None and start <= today


def stated(unit: object) -> dict[str, str]:
    """The date rows that `unit` states, each with the precision a reader applies (the written one, else the default).

    Every reader that shows a unit's date gets its precision from here, so a result never leaves a reader to
    guess how much of a date is known. A precision written without its date shows nothing.
    """
    out: dict[str, str] = {}
    for row in DATE_ROWS:
        if value := getattr(unit, row, None):
            out[row] = value
            out[f"{row}_precision"] = effective(getattr(unit, f"{row}_precision", None))
    return out


def record(unit: object, today: date) -> dict[str, object]:
    """What a reader serves of a unit's dates: each with its precision, and `history: True` once its end has passed.

    Every reader that serves a relation authored by a unit copies this, so none of them decides an
    ended edge itself.
    """
    out: dict[str, object] = dict(stated(unit))
    if is_history(getattr(unit, "until", None), getattr(unit, "until_precision", None), today):
        out["history"] = True
    return out
