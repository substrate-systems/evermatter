"""A pack's manifest against a collection the user mapped it onto (design D6).

Install never revises a mapped collection. A difference blocks when the pack's skill would write rows the collection
refuses: a field the pack declares that the collection lacks or types differently, or a field the collection
requires that the pack does not declare. Each difference is keyed by field and kind, so an accepted one stays
accepted across pack versions while its key matches.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import automatic_collection, record_memory
from ..cli_ops import OpError
from ..structured_collections import CollectionError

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


def blocking(found: list[Difference], accepted: list[str]) -> list[Difference]:
    """The blocking differences that the user has not accepted."""
    return [item for item in found if item.blocking and item.key not in accepted]


def proposal(
    root: Path, collection_id: str, current_text: str, pack_front: Mapping[str, Any], found: list[Difference],
) -> tuple[dict[str, Any], str | None]:
    """The optional pack fields that ``records.validate`` accepts as a revision, and the revised text, or none.

    A field the pack requires is never proposed: adding a required field would make the collection refuse its own rows.
    """
    declared = _fields(pack_front)
    wanted = {item.field: declared[item.field] for item in found
              if item.kind == MISSING and declared[item.field].get("required") is not True}
    accepted: dict[str, Any] = {}
    # Each validate revalidates every row, so the whole optional set goes first and fields go one by one only after a refusal.
    whole = _with_fields(current_text, wanted) if len(wanted) > 1 else None
    if whole is not None and _validates(root, collection_id, whole):
        return _plain(wanted), whole
    # Each try revalidates every row, so only the first few fields are tried one by one; the rest stay differences that the owner sees.
    for name, spec in list(wanted.items())[:MAX_FIELD_TRIES]:
        try_text = _with_fields(current_text, {**accepted, name: spec})
        if try_text is not None and _validates(root, collection_id, try_text):
            accepted[name] = spec
    text = _with_fields(current_text, accepted) if accepted else None
    return _plain(accepted), text


MAX_FIELD_TRIES = 16


def _plain(specs: Mapping[str, Any]) -> dict[str, Any]:
    """The field specs as JSON holds them: YAML reads an unquoted date as a date, which the pack record cannot store."""
    return json.loads(json.dumps(dict(specs), default=str))


def _with_fields(text: str, specs: Mapping[str, Any]) -> str | None:
    try:
        return automatic_collection.with_added_fields(text, dict(specs))
    except (CollectionError, OpError):
        return None


def _validates(root: Path, collection_id: str, text: str) -> bool:
    try:
        record_memory.record_memory(root, action="validate", collection=collection_id, manifest_text=text)
    except (CollectionError, OpError):
        return False
    return True
