"""The author's check of the measurement unit a manifest's number fields declare, run by create and revise.

A number or integer field may declare `unit`, a `measurement-units` registry key. A stored value means a number in
that unit, and history reads earlier values under the current declaration, so a revise adds, changes or removes a
field's unit only while no version of a row ever gave the field a value.
An author may write the unit's exact symbol instead (`mm`); `with_unit_keys` stores the key it names.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from .. import measurement_units, vault
from .. import structured_collections as collections


def unit_key(root: Path, written: str) -> str:
    """The key of the unit whose exact symbol or spelling is `written`; any other text as it is, which the check refuses."""
    known = measurement_units.units(root)
    return written if written in known else next(
        (key for key, unit in known.items() if written in unit.exact), written)


def with_unit_keys(root: Path, manifest_text: str) -> str:
    """`manifest_text` with each field `unit` written as a unit's exact symbol or spelling replaced by its key.

    Agents write `unit: mm` more readily than `unit: millimetre`, and a refusal there made one drop units altogether.
    Only an exact symbol or spelling that names one unit is taken, never a folded name or alias, so the stored key
    means what the author wrote. Every other byte is kept; a manifest this cannot read is returned as it is, and the
    parse that follows refuses it with its own error.
    """
    try:
        _front, _body, front_text = vault.parse_frontmatter(manifest_text, strict=True)
        document = yaml.compose(front_text or "")
    except (yaml.YAMLError, ValueError, TypeError):
        return manifest_text
    known = measurement_units.held(root)
    spans: list[tuple[int, int, str]] = []

    def by_symbol(written: str) -> str | None:
        try:
            unit = measurement_units.resolve(root, written)
        except measurement_units.UnitError:
            return None
        return unit.key if written in unit.exact else None

    def visit(node: Any) -> None:
        if isinstance(node, yaml.MappingNode):
            for name, value in node.value:
                if (getattr(name, "value", None) == "unit" and isinstance(value, yaml.ScalarNode)
                        and value.value not in known and (key := by_symbol(value.value))):
                    spans.append((value.start_mark.index, value.end_mark.index, key))
                else:
                    visit(value)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                visit(item)

    fields = next((value for name, value in getattr(document, "value", ())
                   if getattr(name, "value", None) == "item_schema"), None)
    visit(fields)
    if not spans:
        return manifest_text
    revised = front_text
    for start, end, key in sorted(spans, reverse=True):
        revised = revised[:start] + key + revised[end:]
    return manifest_text.replace(front_text, revised, 1)


#: Why a field's unit is fixed, true whether a current row, only history, or nothing the caller could read holds the
#: value: a refusal that said the field stores values sent an agent to look for a row that history alone kept.
_HELD = "a row may have given it a value, now or in its history (a retracted row or an earlier version counts)"


def require_units(root: Path, proposed: collections.CollectionManifest,
                  current: collections.CollectionManifest | None = None, *,
                  populated: Callable[[str], bool] | None = None) -> None:
    """Refuse a `unit` of `proposed` that the registry does not hold, and any added, changed or removed `unit` of a
    field that a row ever gave a value.

    `populated(field)` says whether a current, retracted or earlier version of a row gave the field a value. None
    means the caller cannot tell cheaply (a file collection), and an existing field counts as holding values: a
    wrong guess costs one new field, while the opposite guess would make stored numbers mean another unit. A legacy
    `units` list vouches for nothing, because any revise rewrites it: grams to no unit with `units: [kg]`, then
    kilograms, would turn 5 g into 5 kg.
    """
    held = {} if current is None else {name: spec for name, spec in current.schema.fields.items()}
    named = {name: spec for name, spec in proposed.schema.fields.items()
             if name in held and held[name].unit != spec.unit or name not in held and spec.unit is not None}
    if not named:
        return
    known = measurement_units.units(root)
    for name, spec in named.items():
        at = f"item_schema.fields.{name}.unit"
        before = held.get(name)
        if spec.unit is None:
            # Only a field this revise keeps reaches here without a unit: its stored unit would be lost.
            if before is not None and (True if populated is None else populated(name)):
                raise collections.CollectionError(
                    "UNIT_CHANGE_REFUSED",
                    f"field {name} keeps unit {before.unit}, since {_HELD}; add a new field for values in another "
                    "unit or with none, and keep this one",
                    {"field": at, "received": None, "current": before.unit},
                )
            continue
        declared = known.get(spec.unit)
        if declared is None:
            hint, way = _key_for(root, spec.unit)
            raise collections.CollectionError(
                "UNKNOWN_MEASUREMENT_UNIT",
                f"{spec.unit!r} is not a measurement-units key; {way}",
                {"field": at, "received": spec.unit, "example": f"{name}: {{type: {spec.type}, unit: {hint or 'gram'}}}"},
            )
        if before is None:
            # A field this revise adds: history still reads an earlier field's values under the same name.
            if populated is not None and populated(name):
                raise collections.CollectionError(
                    "UNIT_CHANGE_REFUSED",
                    f"rows of this collection stored values in an earlier field named {name}, and history still reads "
                    f"them under that name; give the new field with unit {spec.unit} another name",
                    {"field": at, "received": spec.unit},
                )
            continue
        if populated is not None and not populated(name):
            continue
        if before.unit is not None:
            raise collections.CollectionError(
                "UNIT_CHANGE_REFUSED",
                f"field {name} keeps unit {before.unit}, since {_HELD}; add a new field with unit {spec.unit} "
                "instead",
                {"field": at, "received": spec.unit, "current": before.unit},
            )
        raise collections.CollectionError(
            "UNIT_CHANGE_REFUSED",
            f"field {name} cannot take unit {spec.unit}, since {_HELD} and nothing records that value's unit; add "
            f"a new field with unit {spec.unit} instead",
            {"field": at, "received": spec.unit},
        )


def ever_held(conn, collection_id: str, answers: dict[str, bool] | None = None) -> Callable[[str], bool]:
    """`require_units`'s `populated` for a store collection: each field's history is read once, when first asked.

    `answers` keeps each answer for a later caller that reads the same rows and history, such as a revise after its
    validate pass. History it cannot read counts as holding every field.
    """
    # Imported here: the storage module loads the SQL toolkit, which `records` (and so every CLI call) must not.
    from . import typed_storage

    known = {} if answers is None else answers

    def held(field: str) -> bool:
        if field not in known:
            try:
                known[field] = typed_storage.field_ever_held(conn, collection_id, field)
            except typed_storage.TypedStorageError:
                return True  # Not kept: a layout a migration has yet to publish reads on the next ask.
        return known[field]

    return held


def _key_for(root: Path, named: str) -> tuple[str | None, str]:
    """The key of the one unit that `named` names by symbol or name, if any, and what a refusal advises."""
    try:
        key = measurement_units.resolve(root, named).key
    except measurement_units.UnitError as error:
        return None, error.reason if error.code == "UNIT_AMBIGUOUS" else "add the unit to the vocabulary overlay first"
    return key, f"the unit it names is {key!r}"
