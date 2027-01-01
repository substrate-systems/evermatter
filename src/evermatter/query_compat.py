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
from typing import Any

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


def public_filter_annotation():
    """Attach discovery detail without changing legacy predicate validation or defaults."""
    from typing import Annotated

    from pydantic import WithJsonSchema

    return Annotated[list[dict[str, Any]] | None,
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


def text_columns(fields: Mapping[str, Any], filters: Iterable[Any]) -> frozenset[str]:
    """The declared fields whose values these filters compare as the strings they are (`match`).

    A string field always is one. An enum field with a word that is no plain number is one when its filters ask only
    whether a value is that word: read by a leading number, its "5 km" would equal its "5 miles". Under a greater or a
    less, an enum keeps its order by number, so the "10" of a scale that also has "n/a" stays above its "9".
    """
    def is_word(value: Any) -> bool:
        read = _read_number(value)
        return isinstance(value, str) and (read is None or not read[2])

    ordered = {item.get("column") for item in filters
               if isinstance(item, Mapping) and item.get("op", DEFAULT_OP) in ("gt", "gte", "lt", "lte")}
    return frozenset(name for name, spec in fields.items() if spec.type == "string" or (
        spec.type == "enum" and name not in ordered and any(map(is_word, spec.enum or ()))))


def match(row: dict, filt: dict, *, as_string: bool = False) -> bool:
    """Decide one legacy filter. `as_string` is for a column of `text_columns`: its values compare as the
    strings they are, never by a leading number."""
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
    left_number, right_number = (None, None) if as_string else (coerce_num(actual), coerce_num(value))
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
