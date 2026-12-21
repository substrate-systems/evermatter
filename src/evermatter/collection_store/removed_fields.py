"""How a revise that removes schema fields meets the rows that still hold them.

A row that holds a removed field only as an empty value loses that field in the same revise.
A row that holds a real value stops the revise, naming the rows, so the caller can clear them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .. import records
from .. import structured_collections as collections

REMEDY = "empty that field in these rows, or delete them, then revise again"
#: How many item keys a refusal names per field; the count states the rest.
KEY_CAP = 10


def is_empty(value: Any) -> bool:
    # The closed set of JSON empties a record can hold; it never judges what a value means.
    return value is None or (isinstance(value, str | list | dict) and not value)


def _rows(count: int) -> str:
    return f"{count} row" if count == 1 else f"{count} rows"


class Removal:
    """One pass over the stored rows of a revise: which rows lose a removed field and which hold it with a value."""

    def __init__(self, current: Any, proposed: Any) -> None:
        self.names = frozenset(current.schema.fields) - frozenset(proposed.schema.fields)
        #: Item key -> the row's values without its removed empty fields, for each row that changes.
        self.emptied: dict[str, dict[str, Any]] = {}
        #: Removed field -> how many rows hold a value in it, the first few of their keys and the first value's class.
        self._holding: dict[str, dict[str, Any]] = {}

    def admit(self, key: str, values: Mapping[str, Any]) -> Mapping[str, Any]:
        """The row's values as the proposed schema is validated against: without any removed field."""
        present = self.names.intersection(values) if self.names else None
        if not present:
            return values
        kept = {name: value for name, value in values.items() if name not in present}
        full = [name for name in sorted(present) if not is_empty(values[name])]
        for name in full:
            held = self._holding.get(name)
            if held is None:
                held = self._holding[name] = {"rows": 0, "keys": [], "received": records._value_class(values[name])}
            held["rows"] += 1
            if len(held["keys"]) < KEY_CAP:
                held["keys"].append(key)
        if not full:
            self.emptied[key] = kept
        return kept

    def refuse(self) -> None:
        """Refuse the revise when a removed field still holds a value in some row; call after every row was admitted."""
        if not self._holding:
            return
        fields = sorted(self._holding)
        removed = [{"field": name, "rows_with_value": self._holding[name]["rows"], "item_keys": self._holding[name]["keys"]}
                   for name in fields]
        issues = [records._Issue(
            field=name, code="SCHEMA_UNKNOWN_FIELD", received=self._holding[name]["received"],
            reason=f"the field is removed by this revise but still holds a value in {_rows(self._holding[name]['rows'])}",
            headline="item uses fields outside the schema", remediation=REMEDY) for name in fields]
        base = records._issue_refusal(issues)
        held = collections.listed_within(f"{row['field']} has a value in {_rows(row['rows_with_value'])}" for row in removed)
        raise collections.CollectionError(
            base.code, f"{base.reason}: {held}; {REMEDY}", {**base.details, "removed_fields": removed})
