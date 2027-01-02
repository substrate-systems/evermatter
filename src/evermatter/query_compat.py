"""Version-one primitives shared by file queries and the legacy SQL adapter.

These are the existing dataset semantics, not typed v1 comparisons. In
particular membership uses Python string identity and text matching uses
Unicode lower(), not SQLite affinity, LIKE or NOCASE.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from enum import Enum, auto
from typing import Any

from . import word_match

VERSION = 1
OPS = frozenset({"eq", "ne", "gt", "gte", "lt", "lte", "contains", "icontains",
                 "startswith", "in", "nin", "exists", "missing"})
#: The operator a filter without `op` applies.
DEFAULT_OP = "eq"
#: The column that date bounds and `latest` read when a query names none and the columns hold it.
DEFAULT_DATE_COLUMN = "date"


def filter_items_schema() -> dict[str, Any]:
    """The published v1 predicate shape; runtime still accepts the existing dictionaries."""
    return {"type": "array", "items": {
        "type": "object", "properties": {
            "column": {"type": "string", "description": "Column or dotted path."},
            "op": {"type": "string", "enum": sorted(OPS), "default": DEFAULT_OP},
            "value": {},
        }, "required": ["column"], "additionalProperties": True,
    }}


def spelled_filters(filters: Any) -> Any:
    """`filters` with each operator as `OPS` spells it, so `EQ` is `eq`. A near word stays, for the refusal to name."""
    if not isinstance(filters, list):
        return filters
    listed = word_match.known(OPS)
    return [{**item, "op": word_match.same_word(item["op"], listed) or item["op"]}
            if isinstance(item, dict) and "op" in item else item for item in filters]


def public_filter_annotation():
    """Attach discovery detail without changing legacy predicate validation or defaults."""
    from typing import Annotated

    from pydantic import BeforeValidator, WithJsonSchema

    return Annotated[list[dict[str, Any]] | None, BeforeValidator(spelled_filters),
                     WithJsonSchema({"anyOf": [filter_items_schema(), {"type": "null"}]})]
DATE_LIKE = re.compile(r"\d{1,4}[-/]\d")
_NUM_PREFIX = re.compile(r"^[<>≤≥=~\s]+")
_LEADING_NUM = re.compile(r"[+-]?\d+(?:[.,]\d+)?")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


@dataclass
class QueryDataError(Exception):
    code: str
    reason: str

    def as_dict(self) -> dict:
        return {"code": self.code, "reason": self.reason}


def get_field(row: Any, dotted: str) -> Any:
    """Nested access via dotted key — dicts by key, lists by integer index."""
    name = str(dotted)
    if isinstance(row, dict) and "." not in name:
        return row.get(name)
    cur = row
    for part in name.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return cur


#: Digits that a comma cuts as thousands are cut: 1,234 can mean 1.234 or 1234. After a 0 it cuts no thousands.
_GROUPED = re.compile(r"[+-]?(?!0)\d{1,3}(?:,\d{3})+")


def _read_number(value: Any) -> tuple[float, str, bool] | None:
    """The number that a value holds or starts with, the text that follows it, and whether it is all of the value."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value), "", True
    if not isinstance(value, str):
        return None
    whole = value.strip()
    text = _NUM_PREFIX.sub("", whole)
    if not text or DATE_LIKE.match(text) or _UUID.fullmatch(text):
        return None
    matched = _LEADING_NUM.match(text)
    if not matched:
        return None
    found = matched.group(0)
    try:
        return float(found.replace(",", ".")), text[matched.end():], found == whole and not _GROUPED.fullmatch(found)
    except ValueError:
        return None


def coerce_num(value: Any) -> float | None:
    """Best-effort numeric coercion; tolerant of comma decimals and lab operators."""
    read = _read_number(value)
    return None if read is None else read[0]


@dataclass
class Totalled:
    """The numbers that a total reads, and how many of the values it could not read whole."""

    #: Values that are no number and no part of the total. An empty value is not one of them.
    left_out: int = 0
    #: Values that say more than the number that the total takes: a unit, a bound, or digits that a comma groups.
    in_part: int = 0

    def numbers(self, values: Iterable[Any]) -> Iterator[float]:
        for value in values:
            read = _read_number(value)
            # The first number of a time or a duration, such as 1:30:00, is not its amount.
            if read is None or (read[1][:1] == ":" and read[1][1:2].isdecimal()):
                self.left_out += value is not None and (not isinstance(value, str) or bool(value.strip()))
                continue
            self.in_part += not read[2]
            yield read[0]

    def note(self, column: str) -> str | None:
        """What the reply says beside the total, or None when the total read every value whole."""
        if not self.left_out and not self.in_part:
            return None
        return (f"not every value in {column!r} is a plain number: {self.left_out} left out, {self.in_part} read only "
                "in part, as 5 from '<5', 45 from '45 min' or 1.234 from '1,234'")


class Reading(Enum):
    """How one filter compares a column's values."""

    #: By the number that a value holds or starts with, else as text.
    NUMBER = auto()
    #: As the strings they are.
    TEXT = auto()
    #: As one of a fixed set: "5 km" is not "5 miles", and the number 1.0 is 1.
    CHOICE = auto()


@dataclass(frozen=True)
class TextColumns:
    """The declared columns whose values a filter does not compare by a leading number."""

    #: String fields: every comparison.
    strings: frozenset[str] = frozenset()
    #: Enum fields: only whether a value is that choice. Under a greater or a less an enum keeps its order by
    #: number, so the "10" of a scale that also has "n/a" stays above its "9".
    choices: frozenset[str] = frozenset()

    @classmethod
    def of(cls, fields: Mapping[str, Any]) -> TextColumns:
        return cls(*(frozenset(name for name, spec in fields.items() if spec.type == kind)
                     for kind in ("string", "enum")))

    def reading(self, filt: Mapping[str, Any]) -> Reading:
        if filt["column"] in self.strings:
            return Reading.TEXT
        if filt["column"] in self.choices and filt.get("op", DEFAULT_OP) in ("eq", "ne"):
            return Reading.CHOICE
        return Reading.NUMBER


#: Columns without a declared type, such as those of a dataset file.
UNDECLARED = TextColumns()


def _same_choice(actual: Any, value: Any) -> bool:
    """Two texts are one choice only when they are the same. A number is also the text that is wholly that number."""
    if ("" if actual is None else str(actual)) == ("" if value is None else str(value)):
        return True
    if isinstance(actual, str) and isinstance(value, str):
        return False
    left, right = _read_number(actual), _read_number(value)
    return left is not None and right is not None and left[2] and right[2] and left[0] == right[0]


def match(row: dict, filt: dict, *, reading: Reading = Reading.NUMBER) -> bool:
    """Decide one legacy filter, with the values read as `TextColumns.reading` says."""
    column, op, value = filt["column"], filt.get("op", DEFAULT_OP), filt.get("value")
    actual = get_field(row, column)
    if op == "exists":
        return actual not in (None, "")
    if op == "missing":
        return actual in (None, "")
    if op in ("in", "nin"):
        values = value if isinstance(value, list) else [value]
        hit = str(actual) in {str(item) for item in values}
        return hit if op == "in" else not hit
    if op in ("contains", "icontains", "startswith"):
        left = "" if actual is None else str(actual)
        right = "" if value is None else str(value)
        if op == "contains":
            return right in left
        if op == "icontains":
            return right.lower() in left.lower()
        return left.lower().startswith(right.lower())
    if reading is Reading.CHOICE and op in ("eq", "ne"):
        return _same_choice(actual, value) is (op == "eq")
    left_number, right_number = (
        (None, None) if reading is Reading.TEXT else (coerce_num(actual), coerce_num(value)))
    if op in ("eq", "ne"):
        if left_number is not None and right_number is not None:
            equal = left_number == right_number
        else:
            equal = ("" if actual is None else str(actual)) == ("" if value is None else str(value))
        return equal if op == "eq" else not equal
    if actual in (None, ""):
        # An empty field, by the meaning of `missing`, is neither before nor after anything.
        return False
    if left_number is not None and right_number is not None:
        left, right = left_number, right_number
    elif left_number is None and right_number is None:
        left = "" if actual is None else str(actual)
        right = "" if value is None else str(value)
    else:
        return False
    if op == "gt":
        return left > right
    if op == "gte":
        return left >= right
    if op == "lt":
        return left < right
    if op == "lte":
        return left <= right
    raise QueryDataError("BAD_OP", f"unknown filter op {op!r}; allowed: {sorted(OPS)}")


def sort_key(value: Any) -> tuple[int, float, str]:
    number = coerce_num(value)
    return (0, number, "") if number is not None else (1, 0.0, "" if value is None else str(value))


def distinct_key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)


def group_key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def numeric_aggregate(rows: Iterable[dict], func: str, column: str) -> dict:
    """Use Python's ordered numeric reduction without retaining a numeric array."""
    count = 0
    totalled = Totalled()
    values = (get_field(row, column) for row in rows)
    extreme = func in ("min", "max")

    def numbers():
        nonlocal count
        read = (n for v in values if (n := coerce_num(v)) is not None) if extreme else totalled.numbers(values)
        for number in read:
            count += 1
            yield number

    if func == "min":
        value = min(numbers(), default=None)
    elif func == "max":
        value = max(numbers(), default=None)
    else:
        value = sum(numbers())
        if func == "avg" and count:
            value /= count
    if not count:
        return {func: None, "n": 0, "note": f"no numeric values in {column!r}"}
    note = totalled.note(column)
    return {func: value, "n": count, **({"note": note} if note else {})}


def latest_aggregate(rows: Iterable[dict], column: str) -> dict:
    best, best_key = None, None
    for row in rows:
        key = get_field(row, column)
        if key is not None and (best_key is None or str(key) > str(best_key)):
            best, best_key = row, key
    return {"latest_by": column, "row": best}


def profile_kind(name: str, non_null: int, numeric: int, date_like: int,
                 distinct: int, maximum: int) -> str:
    if non_null and ("date" in name.lower() or date_like >= 0.6 * non_null) and numeric < 0.6 * non_null:
        return "date"
    if non_null and numeric >= 0.6 * non_null:
        return "numeric"
    return "categorical" if distinct <= maximum else "text"
