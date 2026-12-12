"""A pack's manifest against a collection the user mapped it onto (design D6).

Install never revises a mapped collection. A difference blocks when the pack's skill would write rows the collection
refuses: a field the pack declares that the collection lacks or types differently, or a field the collection
requires that the pack does not declare. Consent covers the field, kind and both definitions.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import canonical, symbols

BLOCKING = "blocking_differences"


#: The difference kinds: the pack declares a field the collection lacks, declares it with another type, or the
#: collection requires a field the pack does not declare. A fourth, ``natural_key``, is listed and never blocks.
MISSING, OTHER_TYPE, REQUIRED, NATURAL_KEY = "missing", "other_type", "required", "natural_key"
_NATURAL_KEY_FIELD = "(natural key)"


@dataclass(frozen=True, slots=True)
class Difference:
    field: str
    kind: str
    blocking: bool
    detail: str

    @property
    def key(self) -> str:
        return f"{self.field}:{self.kind}"

    def as_dict(self) -> dict[str, Any]:
        return {"key": self.key, "field": self.field, "kind": self.kind, "blocking": self.blocking, "detail": self.detail}


def _fields(front: Mapping[str, Any]) -> Mapping[str, Mapping[str, Any]]:
    schema = front.get("item_schema")
    fields = schema.get("fields") if isinstance(schema, Mapping) else None
    return {name: spec for name, spec in fields.items() if isinstance(spec, Mapping)} if isinstance(fields, Mapping) else {}


def _natural_key(front: Mapping[str, Any]) -> list[str]:
    schema = front.get("item_schema")
    key = schema.get("natural_key") if isinstance(schema, Mapping) else None
    return [str(item) for item in key] if isinstance(key, list) else []


def differences(pack_front: Mapping[str, Any], current_front: Mapping[str, Any]) -> list[Difference]:
    """Every difference between the pack's manifest and the collection's current one, blocking ones first."""
    pack_fields, held_fields = _fields(pack_front), _fields(current_front)
    found: list[Difference] = []
    for name, spec in pack_fields.items():
        if name not in held_fields:
            found.append(Difference(name, MISSING, True, f"the pack declares {name!r} ({spec.get('type')}), which the collection lacks"))
        elif spec.get("type") != held_fields[name].get("type"):
            found.append(Difference(name, OTHER_TYPE, True, f"the pack types {name!r} as {spec.get('type')}, the collection as {held_fields[name].get('type')}"))
    for name, spec in held_fields.items():
        if name not in pack_fields and spec.get("required") is True:
            found.append(Difference(name, REQUIRED, True, f"the collection requires {name!r}, which the pack does not declare"))
    if _natural_key(pack_front) != _natural_key(current_front):
        found.append(Difference(_NATURAL_KEY_FIELD, NATURAL_KEY, False, "the pack and the collection name different natural keys"))
    return found


def assessment(pack: Mapping[str, Any], current: Mapping[str, Any], accepted: list[str]) -> tuple[dict[str, Any] | None, list[str]]:
    """Compare manifests only. A change on either side invalidates consent to that difference."""
    found = differences(pack, current)
    declared, existing = _fields(pack), _fields(current)
    blocked, consent = [], []
    proposed = {}
    for item in found:
        if not item.blocking:
            continue
        spec = declared.get(item.field)
        token = f"{item.key}:{canonical.field_pair(spec, existing.get(item.field))}"
        if token in accepted:
            continue
        blocked.append(item.key)
        consent.append(token)
        # A reference needs a collection binding. Never copy a pack symbol into an owner's manifest.
        if (item.kind == MISSING and spec and spec.get("required") is not True
                and not symbols.reference_values({"item_schema": {"fields": {item.field: spec}}})):
            proposed[item.field] = spec
    if not blocked:
        return None, []
    return {"reason": BLOCKING, "differences": [item.as_dict() for item in found],
            "blocking": blocked, "proposed": _plain(proposed)}, consent


def confirmed_fields(pack: Mapping[str, Any], names: list[str]) -> dict[str, Any]:
    """Use the original typed declarations for exactly the names bound to the confirmed plan."""
    fields = _fields(pack)
    return {name: fields[name] for name in names}


def _plain(specs: Mapping[str, Any]) -> dict[str, Any]:
    """The field specs as JSON holds them: YAML reads an unquoted date as a date, which the pack record cannot store."""
    return json.loads(json.dumps(dict(specs), default=str))
