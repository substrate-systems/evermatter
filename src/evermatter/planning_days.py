"""The two days of a plan item that ends: the day to act by and the last day.

An author sends them as `window_end` and `last_day`, or under the plan's own names. The agenda reads them from the
fields that the plan's `dated` names, and from the window fields where it names none. So a write puts each day where the
plan reads it (`place`), and its reply names both (`both_days`). A day that the plan does not read would warn of nothing.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import planning
from . import structured_collections as collections
from .structured_collections import CollectionError

_DATE_TYPES = collections.FOLLOW_UP_ROLE_TYPES["deferred_until"]


@dataclass(frozen=True, slots=True)
class _Roles:
    """The fields that the agenda reads once a write has added Planning's own fields: start, day to act by, last day."""

    starts: str | None
    ends: str | None
    due: str | None

    def lacking(self) -> list[str]:
        """What a revision of the plan must name before it has a place for each of the two days."""
        needs = []
        if self.ends is None:
            needs.append(f"name {planning.WINDOW_END}, declared as a date field, as dated.ends")
        if self.due is not None and self.due in (self.ends, planning.WINDOW_END):
            needs.append(f"name another date field, such as {planning.LAST_DAY}, as dated.due")
        return needs


def _roles(manifest: collections.CollectionManifest) -> _Roles:
    declared = manifest.dated or collections.DatedDeclaration()
    if declared.starts is None and declared.ends is None:
        return _Roles(planning.WINDOW_START, planning.WINDOW_END, declared.due)
    return _Roles(declared.starts, declared.ends, declared.due)


def place(
    manifest: collections.CollectionManifest, supplied: Mapping[str, Any], stored: Mapping[str, Any] | None,
    day: Any,
) -> tuple[dict[str, Any], list[str]]:
    """A write's values with each of the two days in the field that the plan reads, and what its reply says of that.

    ``stored`` is the item of an update, None for an add, and ``day`` the owner's day (`agenda.local_day`). The refusal
    of a day without a place names both days and what to add to the plan.
    """
    roles, declared = _roles(manifest), manifest.schema.fields
    values, said = dict(supplied), []
    act, last = values.get(planning.WINDOW_END), values.get(planning.LAST_DAY)
    # A plan that declares `last_day` beside another due field uses it for something else.
    means_due = last is not None and not (planning.LAST_DAY in declared and roles.due not in (None, planning.LAST_DAY))
    elsewhere = means_due and roles.due not in (None, planning.LAST_DAY)
    due = None if roles.due in (None, planning.WINDOW_END) else values.get(roles.due)
    needs = roles.lacking()
    if last is not None and planning.LAST_DAY not in declared and manifest.dated_refusal is not None:
        raise CollectionError(
            "INVALID_PLAN", f"this plan has no {planning.LAST_DAY}, and Planning cannot add it beside a dated that it "
            f"cannot read: {manifest.dated_refusal.reason}; revise the plan's dated first")

    if act is not None:
        act = planning._date(act, planning.WINDOW_END).isoformat()  # noqa: SLF001
    if act is not None and needs:
        if means_due or due is not None:
            raise CollectionError(
                "INVALID_PLAN", f"this plan has no place for both days, {act} to act by and {last if means_due else due} "
                f"as the last day; revise the plan to {' and to '.join(needs)}, then save both again")
        if roles.due != planning.WINDOW_END:
            said.append(f"This plan does not read {planning.WINDOW_END}, so {act} gives no warning; to get one, revise "
                        f"the plan to {' and to '.join(needs)}")
    elif act is not None and roles.ends not in values:
        values[roles.ends] = values.pop(planning.WINDOW_END)
        said.append(f"This plan keeps the day to act by in {roles.ends}")

    if elsewhere:
        if needs or (values if roles.ends in values else stored or {}).get(roles.ends) is None:
            raise CollectionError(
                "INVALID_PLAN", f"this plan keeps the last day in {roles.due}, which may hold this item's only day to "
                f"act by; send the day to act by as {planning.WINDOW_END} and the last day, {last}, as {roles.due}"
                + (f", after you revise the plan to {' and to '.join(needs)}" if needs else ""))
        if due is not None and _day(due, day) != _day(last, day):
            raise CollectionError(
                "INVALID_PLAN", f"{planning.LAST_DAY} says {last} and {roles.due} says {due}, and this plan keeps the "
                f"last day in {roles.due}; send the last day there alone")
        del values[planning.LAST_DAY]
        values.setdefault(roles.due, last)
        said.append(f"This plan keeps the last day in {roles.due}")
    elif last is not None and roles.due is None and planning.LAST_DAY in declared and (
            declared[planning.LAST_DAY].type not in _DATE_TYPES):
        said.append(f"In this plan {planning.LAST_DAY} is no date field, so that day gives no warning")

    for name in {roles.ends, roles.due or planning.LAST_DAY} & values.keys() & declared.keys():
        if declared[name].type == "datetime" and (bare := _bare(values[name])) is not None:
            values[name] = dt.datetime.combine(bare, dt.time(), tzinfo=day.zone).isoformat()
    return values, said


def item_decides(manifest: collections.CollectionManifest, supplied: Mapping[str, Any]) -> bool:
    """Whether `place` takes or refuses an update's last day by the day to act by that its item already holds."""
    roles = _roles(manifest)
    return (supplied.get(planning.LAST_DAY) is not None and roles.due not in (None, planning.LAST_DAY)
            and planning.LAST_DAY not in manifest.schema.fields and not roles.lacking()
            and roles.ends not in supplied and supplied.get(planning.WINDOW_END) is None)


def both_days(
    manifest: collections.CollectionManifest, values: Mapping[str, Any], stored: Mapping[str, Any] | None, day: Any,
) -> str | None:
    """What the reply says when a write gives an item its second day or changes one of two; None otherwise."""
    end, due = _two(manifest, {**(stored or {}), **values}, day)
    if end is None or due is None or (end, due) == _two(manifest, stored or {}, day):
        return None
    if _started(manifest, {**(stored or {}), **values}):
        return f"The item ends on {end} and is due on {due}"
    if end == due:
        return f"{due} is now the day to act by and the last day"
    if end > due:
        return f"The day to act by, {end}, is after the last day, {due}"
    return f"The day to act by is now {end}, and the last day is {due}"


def put_off_past(
    manifest: collections.CollectionManifest, values: Mapping[str, Any], stored: Mapping[str, Any] | None, day: Any,
) -> str | None:
    """What the reply says when a write puts an item off past one of its days that is still ahead; None otherwise."""
    follow_up = manifest.follow_up
    own = follow_up.deferred_until if follow_up is not None else None
    until = _day(values.get(own or planning.DEFERRED_UNTIL), day)
    item = {**(stored or {}), **values}
    end, due = _two(manifest, item, day)
    if until is None:
        return None
    passed = [found for found in (end, due) if found is not None and day.today.isoformat() <= found < until]
    if not passed:
        return None
    if end is None or due is None or end == due:
        return f"{until} is after its last day, {passed[0]}, so nothing reminds you before it ends"
    if _started(manifest, item) or end > due:
        words = " and ".join(f"{found}, {name}" for found, name in ((due, "the day it is due"), (end, "its end"))
                             if found in passed)
        return f"{until} is after {words}, so nothing reminds you before that"
    if passed == [end]:
        return f"{until} is after {end}, the day to act by, and nothing reminds you before it; the item ends on {due}"
    if passed == [due]:
        return f"{until} is after its last day, {due}, so nothing reminds you before it ends"
    return (f"{until} is after {end}, the day to act by, and after its last day, {due}, so nothing reminds you before "
            "it ends")


def _two(manifest: collections.CollectionManifest, item: Mapping[str, Any], day: Any) -> tuple[str | None, str | None]:
    """The owner's days that the agenda reads as the item's end and due day; one field for both gives the due day."""
    roles = _roles(manifest)
    end = None if roles.ends is None or roles.ends == roles.due else item.get(roles.ends)
    return _day(end, day), _day(item.get(roles.due) if roles.due else None, day)


def _started(manifest: collections.CollectionManifest, item: Mapping[str, Any]) -> bool:
    roles = _roles(manifest)
    return roles.starts is not None and item.get(roles.starts) is not None


def _bare(value: Any) -> dt.date | None:
    """The date of a value that holds no time, or None."""
    if type(value) is dt.date:
        return value
    try:
        return dt.date.fromisoformat(value) if type(value) is str else None
    except ValueError:
        return None


def _day(value: Any, day: Any) -> str | None:
    """The owner's day that a date or a time falls on, as the agenda reads it; None for any other value."""
    if (bare := _bare(value)) is not None:
        return bare.isoformat()
    try:
        at = value if type(value) is dt.datetime else dt.datetime.fromisoformat(value) if type(value) is str else None
    except ValueError:
        return None
    return None if at is None else day.day((at if at.tzinfo else at.replace(tzinfo=dt.UTC)).isoformat())
