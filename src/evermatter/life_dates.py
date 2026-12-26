"""Calendar arithmetic for life dates at day, month or year precision."""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date

from .page_fields import LIFE_DATE_END

# The ISO spellings separate the three precisions. The calendar validates the values.
# nosemgrep: ep-word-regex -- ISO date syntax, not words or meaning.
_ISO_PERIOD = re.compile(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?")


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
            midpoint = self.earliest + (self.latest - self.earliest) // 2
            day = min(midpoint, through)
            return day, day
        return min(self.earliest, through), min(self.latest, through)


def forms(bound: str) -> str:
    text = "Use YYYY-MM-DD, YYYY-MM or YYYY. Add ~ for an estimate (for example 2011~)."
    if bound == LIFE_DATE_END:
        text += " Use ../YYYY-MM-DD for a date on or before that day."
    return text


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
