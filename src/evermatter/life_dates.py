"""Calendar arithmetic for life dates at day, month or year precision."""

from __future__ import annotations

import re
from calendar import monthrange
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .page_fields import LIFE_DATE_END, LIFE_DATE_START

# The ISO spellings separate the three precisions. The calendar validates the values.
# nosemgrep: ep-word-regex -- ISO date syntax, not words or meaning.
_ISO_PERIOD = re.compile(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?")
INVALID_LIFE_DATE = "INVALID_LIFE_DATE"


class LifeDateError(ValueError):
    def __init__(self, field: str, detail: str, remediation: str) -> None:
        self.field = field
        self.detail = detail
        self.remediation = remediation
        super().__init__(f"{detail} {remediation}")


@dataclass(frozen=True, slots=True)
class LifeDate:
    earliest: date
    latest: date
    period: str
    estimated: bool = False
    upper_bound: bool = False

    @property
    def display(self) -> str:
        if self.upper_bound:
            return f"on or before {self.period}"
        if self.estimated:
            return f"about {self.period}"
        return self.period

    def counted_bounds(self, through: date) -> tuple[date, date]:
        if self.estimated:
            if len(self.period) == 4:
                middle = date(self.earliest.year, 7, 1)
            else:
                middle = self.earliest + (self.latest - self.earliest) // 2
            day = min(middle, through)
            return day, day
        return min(self.earliest, through), min(self.latest, through)


def forms(bound: str) -> str:
    text = "Use YYYY-MM-DD, YYYY-MM or YYYY. Add ~ for an estimate (for example 2011~)."
    if bound == LIFE_DATE_END:
        text += " Use ../YYYY-MM-DD for a date on or before that day."
    return text


def bootstrap_rule(fields: Mapping[str, str]) -> str | None:
    birth = fields.get(LIFE_DATE_START)
    death = fields.get(LIFE_DATE_END)
    targets = [target for target in (
        f"birthdays and stated ages in {birth}" if birth else None,
        f"deaths in {death}" if death else None,
    ) if target]
    if not targets:
        return None
    rule = f"Save {' and '.join(targets)}. Use YYYY[-MM[-DD]][~] (~ means estimated)."
    if birth:
        rule += " For an age stated on a day: that day's year minus the age, one less before 1 July, with ~."
    if death:
        rule += " Death also takes ../YYYY-MM-DD."
    return rule


def parse(value: object, bound: str) -> LifeDate:
    """Parse one ISO period or a year/day typed by YAML."""
    if type(value) is date:
        return LifeDate(value, value, value.isoformat())
    if type(value) is int and 1 <= value <= 9999:
        value = f"{value:04d}"
    if not isinstance(value, str):
        raise ValueError(forms(bound))

    upper_bound = value.startswith("../")
    estimated = value.endswith("~")
    period = value.removeprefix("../").removesuffix("~")
    if not _ISO_PERIOD.fullmatch(period) or (
        upper_bound and (bound != LIFE_DATE_END or estimated or len(period) != 10)
    ):
        raise ValueError(forms(bound))
    try:
        year = int(period[:4])
        if len(period) == 10:
            earliest = latest = date.fromisoformat(period)
        elif len(period) == 7:
            month = int(period[5:7])
            earliest = date(year, month, 1)
            latest = date(year, month, monthrange(year, month)[1])
        else:
            earliest, latest = date(year, 1, 1), date(year, 12, 31)
    except ValueError as exc:
        raise ValueError(forms(bound)) from exc
    return LifeDate(date.min if upper_bound else earliest, latest, period, estimated, upper_bound)


def parse_field(value: object, field: str, bound: str) -> LifeDate:
    try:
        return parse(value, bound)
    except ValueError as exc:
        raise LifeDateError(field, f"{field} has an invalid date.", forms(bound)) from exc


def owner_day(root: Path) -> date:
    from . import agenda, temporal
    from .governance import principal

    # Read only the owner's clock preference. Page checks keep the caller's principal.
    with principal.request_scope(principal.owner_principal()):
        return agenda.local_day(root, temporal.now()).today


def check_forms(front: Mapping[str, Any], fields: Mapping[str, str]) -> None:
    """Refuse a value that the YAML writer would refuse first. A list is left to `check_page`, which knows the type."""
    for bound, field in fields.items():
        if field in front and not isinstance(front[field], list):
            parse_field(front[field], field, bound)


def facets_of_several(types: Any, type_name: str) -> set[str]:
    """The facets that the type declares to take several values. One named as a life date is none: its own rules hold."""
    definition = types.resolve(type_name)
    return {facet.name for facet in types.facets_for(definition.id) if facet.cardinality == "multi"} if definition else set()


def check_page(
    root: Path, path: str, front: Mapping[str, Any], fields: Mapping[str, str], today: date,
) -> dict[str, LifeDate]:
    """Check the dates of an entity page against its type, each other and the local day."""
    from .kind_move import page_entity_types

    if not any(field in front for field in fields.values()):
        return {}
    types = page_entity_types(root, path, front)
    type_name = str(front.get("entity_type") or "")
    definition = types.resolve(type_name)
    facets = types.facets_for(definition.id) if definition else ()
    several = facets_of_several(types, type_name)
    parsed = {
        bound: parse_field(front[field], field, bound)
        for bound, field in fields.items()
        if field in front and field not in several
    }
    allows_dates = types.has_life_span(type_name) or any(
        facet.name in fields.values() for facet in facets
    )
    for bound, value in parsed.items():
        field = fields[bound]
        if not allows_dates:
            raise LifeDateError(
                field, f"{field} is not allowed on entity type {type_name!r} with life_span: false.",
                f"Remove {field} or use an entity type that allows life dates.",
            )
        if value.earliest > today:
            raise LifeDateError(
                field, f"{field} starts after the owner's local day ({today}).",
                f"Set {field} to a date or period that starts on or before {today}. {forms(bound)}",
            )
    birth, death = parsed.get(LIFE_DATE_START), parsed.get(LIFE_DATE_END)
    if birth is not None and death is not None and death.latest < birth.earliest:
        start, end = fields[LIFE_DATE_START], fields[LIFE_DATE_END]
        raise LifeDateError(
            end, f"{end} ends before the earliest day of {start}.",
            f"Set {end} to a date or period that can reach {birth.earliest}. {forms(LIFE_DATE_END)}",
        )
    return parsed


def _full_years(birth: date, through: date) -> int:
    before_birthday = (through.month, through.day) < (birth.month, birth.day)
    return max(0, through.year - birth.year - before_birthday)


def _years_text(years: int) -> str:
    return str(years) if years else "under 1"


def age(birth: LifeDate, death: LifeDate | None, today: date) -> str | None:
    """Count full years across the possible days of already validated dates."""
    if death is not None and death.upper_bound:
        return None
    earliest_end, latest_end = death.counted_bounds(today) if death else (today, today)
    earliest_birth, latest_birth = birth.counted_bounds(latest_end)
    lower = _full_years(latest_birth, earliest_end)
    upper = _full_years(earliest_birth, latest_end)
    if lower == upper:
        text = _years_text(lower)
    elif upper == lower + 1:
        text = f"{_years_text(lower)} or {_years_text(upper)}"
    else:
        text = f"from {_years_text(lower)} to {_years_text(upper)}"
    return f"about {text}" if birth.estimated or (death is not None and death.estimated) else text
