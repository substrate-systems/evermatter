"""How current a served row is: when it last changed, and a note for a `date` value that passed since.

The note is a pure function over a row's values, the collection's field types, the owner's local day and the row's
last change. It reads types and times only: never a field name, a value's words or a declaration. A note says that
the date passed while the row stayed as it was; it never says that anything renewed, ended or is overdue, and no
write is needed to clear it. A value that was already past when the row was written never fires.

`mark` puts the age and the notes on a row that a reply shows. Who may see an age is the caller's decision.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import time_zone_setting
from .collection_store import import_time
from .governance import principal

#: The one field type a note reads: a calendar date, which the item schema fixes.
DATE_TYPE = "date"
#: The most rows an entry sentence names; the rest are counted.
NAMED_ROWS = 3

CHANGED = "changed"
BASIS = "changed_basis"
DATE_PASSED = "date_passed"
#: What a reply says once for rows whose last change no store records: a file collection keeps no commit time, and a
#: file's modification time is not the row's. Said per row, it would grow a page of thousands of rows by a constant.
UNKNOWN = "Row ages are unknown for this collection."
#: What a reply says when its caller's field plan withholds a field, so its rows carry no age.
WHOLE_ROWS_ONLY = "Row ages are shown to readers of whole rows."
#: What the recall `records` block says when egress may hold back a link from its reader: the block shows no link, so
#: it cannot mark the rows whose age such a link would move, and gives none.
LINK_HELD = "Row ages are not shown, because a link in these rows may be held back from this reader."
#: A row's `changed` when egress may hold back one of its links from the caller: a write to that link moves the age.
WITHHELD = "withheld"


@dataclass(frozen=True, slots=True)
class Day:
    """The owner's local today and the zone it is read in: UTC when no usable zone is set, and `known` is then false."""

    today: dt.date
    zone: dt.tzinfo
    known: bool = True


def returned_rows(reply: Any) -> list[Any]:
    """Every row of the queried collection that a flat reply returns: its page, and the one row that a ``latest``
    aggregate returns outside the page."""
    if not isinstance(reply, Mapping):
        return []
    rows = reply.get("rows")
    aggregate = reply.get("aggregate")
    latest = aggregate.get("row") if isinstance(aggregate, Mapping) else None
    return [*(rows if isinstance(rows, list) else ()), *([latest] if isinstance(latest, dict) else ())]


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def owner_day(vault_root: Path) -> Day:
    """Today in the owner's zone, read as the agenda reads it; the UTC date when no usable zone is set."""
    # Only the owner's clock setting is read as the owner. Every other check keeps the caller's principal.
    with principal.request_scope(principal.owner_principal()):
        found = time_zone_setting.current(Path(vault_root))
    zone = import_time.zone(found.name) if found.name else None
    return Day(_now().astimezone(zone or dt.UTC).date(), zone or dt.UTC, zone is not None)


def date_fields(fields: Mapping[str, Any]) -> frozenset[str]:
    """The names of the fields a collection's schema types as a plain `date`."""
    return frozenset(name for name, spec in fields.items() if spec.type == DATE_TYPE and spec.references is None)


def notes(values: Iterable[tuple[str, Any]], dates: frozenset[str], changed: str | None, day: Day) -> tuple[str, ...]:
    """A note for each `date` value later than the row's last change and earlier than the owner's today.

    ``changed`` is the row's last change as served (an exact commit time, or the legacy checkpoint that bounds it:
    a checkpoint earlier than the value still proves the row did not change since the date). None gives no note.
    """
    if changed is None:
        return ()
    last = _local_day(changed, day.zone)
    if last is None:
        return ()
    out = []
    for name, value in values:
        when = _date(value) if name in dates else None
        if when is not None and last < when < day.today:
            out.append(f"{name} {when.isoformat()} has passed since this row last changed ({last.isoformat()})")
    return tuple(out)


def _local_day(instant: str, zone: dt.tzinfo) -> dt.date | None:
    try:
        parsed = dt.datetime.fromisoformat(instant)
    except (TypeError, ValueError):
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)).astimezone(zone).date()


def _date(value: Any) -> dt.date | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def summary(noted: Iterable[tuple[str, str, tuple[str, ...]]]) -> str | None:
    """The entry clause for rows with a note: the `NAMED_ROWS` most recently changed, then a count of the rest.

    ``noted`` holds (row label, last change, notes) for each row whose note fired. None when no row has one.
    """
    ordered = sorted(((label, changed, found) for label, changed, found in noted if found),
                     key=lambda row: row[1], reverse=True)
    if not ordered:
        return None
    named = "; ".join(f"{label}: {', '.join(found)}" for label, _, found in ordered[:NAMED_ROWS])
    rest = len(ordered) - NAMED_ROWS
    more = f" {rest} more {'row carries' if rest == 1 else 'rows carry'} such a note." if rest > 0 else ""
    return f"A date passed since the row last changed: {named}.{more}"


def mark(rows: Sequence[Any], ages: Sequence[Any], fields: Mapping[str, Any], day: Day,
         links: Mapping[str, bool] | None = None, *, values: Sequence[Mapping[str, Any]] | None = None) -> list[bool]:
    """Put on each row its last change, that change's basis when it is only a bound, and its date-passed notes.

    ``ages`` holds, for each row in order, an object with ``changed`` and ``basis`` (`collection_store.row_ages.Age`),
    or None for a row with no known age, which is left as it is. ``links`` is None for a caller from whom no link
    can be held back; otherwise it maps each field that can hold a link to whether a served row shows all of it.
    A row shows its age only when it shows a value for each of them; any other row's `changed` reads `WITHHELD`,
    with no basis and no note. ``values`` holds each row's shown fields where the reply nests them in an object of
    their own, such as an exact-title match; None when the row itself holds them.

    Returns, for each row, whether its age reaches the caller, so that another signal which moves with each write
    to the row, such as its id, goes to the same rows.
    """
    dates = date_fields(fields)
    told = []
    for row, age, shown in zip(rows, ages, rows if values is None else values, strict=True):
        if not isinstance(row, dict) or age is None:
            told.append(False)
            continue
        taken = set(fields) | set(row)
        slot = _slot(CHANGED, taken)
        # The test reads the served row alone: a held-back link reads like one never saved, so both rows lose
        # their age alike, and an array or object of links can drop a member unseen, so it never passes.
        told.append(links is None or all(whole and shown.get(name) is not None for name, whole in links.items()))
        if not told[-1]:
            row[slot] = WITHHELD
            continue
        found = notes(list(shown.items()), dates, age.changed, day)
        row[slot] = age.changed
        if age.basis is not None:
            row[_slot(BASIS, taken)] = age.basis
        if found:
            row[_slot(DATE_PASSED, taken)] = list(found)
    return told


def widest(fields: Mapping[str, Any]) -> dict[str, Any]:
    """The largest addition `mark` can make to one row of a collection with ``fields``, for a page sized before."""
    from .collection_store.row_ages import AT_OR_BEFORE

    taken = set(fields)
    longest = "0000-00-00T00:00:00.000000+00:00"
    note = [f"{name} 0000-00-00 has passed since this row last changed (0000-00-00)" for name in date_fields(fields)]
    return {_slot(CHANGED, taken): longest, _slot(BASIS, taken): AT_OR_BEFORE,
            **({_slot(DATE_PASSED, taken): note} if note else {})}


def _slot(name: str, taken: set[str]) -> str:
    while name in taken:
        name = f"row_{name}"
    return name
