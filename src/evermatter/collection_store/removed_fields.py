"""How a revise that removes schema fields meets the items that still hold them.

A revise never changes item values, so it refuses while any current item holds a removed field, blank or not.
The refusal names the field, the items and the call that removes the field from each, so the caller can clear them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .. import records
from .. import structured_collections as collections

#: How many item keys a refusal names per field; the count states the rest.
KEY_CAP = 10


def _items(count: int) -> str:
    return f"{count} item" if count == 1 else f"{count} items"


class Removal:
    """The fields that a revise removes, and the current items that still hold each."""

    def __init__(self, current: Any, proposed: Any, *, planning: bool) -> None:
        self.names = frozenset(current.schema.fields) - frozenset(proposed.schema.fields)
        self._required = {name for name in self.names if current.schema.fields[name].required}
        self._planning = planning
        #: Removed field -> how many items hold it, the first few of their keys and the first value's class.
        self._holding: dict[str, dict[str, Any]] = {}

    def admit(self, key: str, values: Mapping[str, Any]) -> Mapping[str, Any]:
        """The item's values as the proposed schema is validated against: without any removed field."""
        present = self.names.intersection(values) if self.names else None
        if not present:
            return values
        for name in sorted(present):
            held = self._holding.get(name)
            if held is None:
                held = self._holding[name] = {"count": 0, "keys": [], "received": records._value_class(values[name])}
            held["count"] += 1
            if len(held["keys"]) < KEY_CAP:
                held["keys"].append(key)
        return {name: value for name, value in values.items() if name not in present}

    def _advice(self, name: str) -> str:
        """What the caller does for one field: list the items, remove the field from each, then revise again."""
        held = self._holding[name]
        more = held["count"] - len(held["keys"])
        keys = ", ".join(held["keys"]) + (f" and {more} more" if more else "")
        query = json.dumps({"version": 1, "select": ["item_key"], "where": {"not": {"field": name, "op": "is_missing"}}})
        # A Planning item takes no deletion list: its update clears a field by setting it to null.
        clear = (f"a Planning update that sets {name} to null" if self._planning
                 else f'a Records update with delete_fields ["{name}"]')
        # The query filters only a field with a filter index; select reads any field, absent when an item lacks it.
        listing = (f"list them with {query} as the Records tool's query argument (a field without a filter index "
                   f'refuses that filter: select ["item_key", "{name}"] and take the rows that return it), '
                   f"remove the field from each with {clear}")
        if name in self._required:
            return (f"{name} is required, and {_items(held['count'])} hold it (item keys: {keys}). Revise first to make "
                    f"{name} optional; then {listing}, and revise again to remove {name}.")
        return (f"{name} is removed by this revise, but {_items(held['count'])} still hold it, blank values included "
                f"(item keys: {keys}). {listing[0].upper()}{listing[1:]}, then revise again.")

    def refuse(self) -> None:
        """Refuse the revise when a removed field is still held; call after every item was admitted."""
        if not self._holding:
            return
        fields = sorted(self._holding)
        issues = [records._Issue(
            field=name, code="SCHEMA_UNKNOWN_FIELD", received=self._holding[name]["received"],
            reason=self._advice(name), headline="item uses fields outside the schema", remediation=self._advice(name))
            for name in fields]
        base = records._issue_refusal(issues)
        held = collections.listed_within(f"{name} ({_items(self._holding[name]['count'])})" for name in fields)
        raise collections.CollectionError(base.code, f"{base.reason}: {held}", {
            **base.details,
            "remediation": " ".join(issue.remediation for issue in issues),
            "removed_fields": [{"field": name, "items_holding": self._holding[name]["count"],
                                "item_keys": self._holding[name]["keys"]} for name in fields]})
