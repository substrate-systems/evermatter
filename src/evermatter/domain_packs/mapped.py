"""A pack's manifest against a collection the user mapped it onto (design D6).

Install never revises a mapped collection. Missing fields, type changes and tighter row constraints block.
Consent covers the top-level field, kind and both definitions, including nested declarations.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .. import structured_collections as collections
from . import canonical, symbols

BLOCKING = "blocking_differences"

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


def _restriction(pack: object, current: Mapping[str, Any], *, array_item: bool = False) -> str | None:
    """Which constraint can refuse a value? Records reports unresolved references after accepting the row."""
    # Records validated the destination. An incomplete preview can still carry unvalidated pack fields.
    kind = current.get("type")
    if not isinstance(pack, Mapping) or kind != pack.get("type"):
        return OTHER_TYPE
    # Required checks the presence of a named field. It has no effect on an array element.
    if not array_item and current.get("required") and not pack.get("required"):
        return REQUIRED
    if kind == "enum" and isinstance(pack.get("enum"), list):
        allowed = collections.FieldSpec(kind, enum=tuple(current["enum"]))
        try:
            for option in pack["enum"]:
                collections.validate_field_value("enum", option, allowed)
        except collections.CollectionError:
            return "enum"
    if kind == "array":
        return _restriction(pack.get("items"), current["items"], array_item=True)
    declared, existing = pack.get("properties", {}), current.get("properties", {})
    # Consent binds a single kind to both field definitions, independent of property order.
    for name in sorted(existing):
        child = existing[name]
        # Objects allow undeclared properties of any JSON type. Even an optional declaration constrains one.
        if not isinstance(declared, Mapping) or name not in declared:
            return REQUIRED if child.get("required") else "property"
        if reason := _restriction(declared[name], child):
            return reason
    return None


def differences(pack_front: Mapping[str, Any], current_front: Mapping[str, Any]) -> list[Difference]:
    """Every difference between the pack's manifest and the collection's current one, blocking ones first."""
    pack_fields, held_fields = _fields(pack_front), _fields(current_front)
    found: list[Difference] = []
    for name, spec in pack_fields.items():
        if name not in held_fields:
            found.append(Difference(name, MISSING, True, f"the pack declares {name!r} ({spec.get('type')}), which the collection lacks"))
            continue
        current = held_fields[name]
        # JSON keeps enum options such as true, 1 and 1.0 distinct where Python equality conflates them.
        before = json.dumps(spec, sort_keys=True, ensure_ascii=False, default=str)
        after = json.dumps(current, sort_keys=True, ensure_ascii=False, default=str)
        if before != after:
            reason = _restriction(spec, current)
            found.append(Difference(name, reason or "definition", bool(reason),
                                    f"the pack declares {name!r} as {before}, the collection as {after}"))
    for name, spec in held_fields.items():
        if name not in pack_fields:
            required = spec.get("required") is True
            verb = "requires" if required else "allows"
            found.append(Difference(name, REQUIRED if required else "extra", required,
                                    f"the collection {verb} {name!r}, which the pack does not declare"))
    pack_key, current_key = _natural_key(pack_front), _natural_key(current_front)
    if pack_key != current_key:
        found.append(Difference(_NATURAL_KEY_FIELD, NATURAL_KEY, False,
                                f"the pack uses {pack_key!r} as its natural key, the collection uses {current_key!r}"))
    return sorted(found, key=lambda item: not item.blocking)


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
    """The typed declarations in ``front``, the resolved pack manifest, for exactly the names bound to the confirmed plan."""
    fields = _fields(pack)
    return {name: fields[name] for name in names}


def _plain(specs: Mapping[str, Any]) -> dict[str, Any]:
    """The field specs as JSON holds them: YAML reads an unquoted date as a date, which the pack record cannot store."""
    return json.loads(json.dumps(dict(specs), default=str))
