"""The author's check of the measurement unit a manifest's number fields declare, run by create and revise.

A number or integer field may declare `unit`, a `measurement-units` registry key. A stored value means a number in
that unit, so a revise may add a unit only where no stored value can mean something else, and never changes one.
An author may write the unit's exact symbol instead (`mm`); `with_unit_keys` stores the key it names.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from .. import measurement_units, vault
from .. import structured_collections as collections


def with_unit_keys(root: Path, manifest_text: str) -> str:
    """`manifest_text` with each field `unit` written as a unit's exact symbol replaced by that unit's key.

    Agents write `unit: mm` more readily than `unit: millimetre`, and a refusal there made one drop units altogether.
    Only an exact symbol is taken, never a folded name or alias: the registry keeps symbols unique and immutable, so
    the stored key means what the author wrote. Every other byte is kept; a manifest this cannot read is returned as
    it is, and the parse that follows refuses it with its own error.
    """
    try:
        _front, _body, front_text = vault.parse_frontmatter(manifest_text, strict=True)
        document = yaml.compose(front_text or "")
    except (yaml.YAMLError, ValueError, TypeError):
        return manifest_text
    known = measurement_units.units(root)
    by_symbol = {unit.symbol: key for key, unit in known.items()}
    spans: list[tuple[int, int, str]] = []

    def visit(node: Any) -> None:
        if isinstance(node, yaml.MappingNode):
            for name, value in node.value:
                if (getattr(name, "value", None) == "unit" and isinstance(value, yaml.ScalarNode)
                        and value.value not in known and value.value in by_symbol):
                    spans.append((value.start_mark.index, value.end_mark.index, by_symbol[value.value]))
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


def require_units(root: Path, proposed: collections.CollectionManifest,
                  current: collections.CollectionManifest | None = None, *,
                  populated: Callable[[str], bool] | None = None) -> None:
    """Refuse a new or changed `unit` of `proposed` that the registry does not hold or stored values contradict.

    `populated(field)` says whether a current row holds a value in the field. None means the caller cannot tell
    cheaply (a file collection), and the field counts as holding values: a wrong guess costs one new field, while the
    opposite guess would make stored numbers mean another unit.
    """
    held = {} if current is None else {name: spec for name, spec in current.schema.fields.items()}
    named = {name: spec for name, spec in proposed.schema.fields.items()
             if spec.unit is not None and (name not in held or held[name].unit != spec.unit)}
    if not named:
        return
    known = measurement_units.units(root)
    for name, spec in named.items():
        at = f"item_schema.fields.{name}.unit"
        declared = known.get(spec.unit)
        if declared is None:
            hint = _key_for(root, spec.unit)
            raise collections.CollectionError(
                "UNKNOWN_MEASUREMENT_UNIT",
                f"{spec.unit!r} is not a measurement-units key"
                + (f"; the unit it names is {hint!r}" if hint else "; add the unit to the vocabulary overlay first"),
                {"field": at, "received": spec.unit, "example": f"{name}: {{type: {spec.type}, unit: {hint or 'gram'}}}"},
            )
        before = held.get(name)
        if before is None:
            continue
        has_values = True if populated is None else populated(name)
        if before.unit is not None and has_values:
            raise collections.CollectionError(
                "UNIT_CHANGE_REFUSED",
                f"field {name} stores values in {before.unit}, so its unit cannot change; add a new field with unit "
                f"{spec.unit} instead",
                {"field": at, "received": spec.unit, "current": before.unit},
            )
        if before.unit is None and has_values and tuple(before.units) != (declared.symbol,):
            raise collections.CollectionError(
                "UNIT_CHANGE_REFUSED",
                f"field {name} already stores values whose unit nothing records, so it cannot take unit {spec.unit}; "
                f"add a new field with unit {spec.unit} instead",
                {"field": at, "received": spec.unit},
            )


def _key_for(root: Path, named: str) -> str | None:
    """The key of the one unit that `named` names by symbol or name, for a refusal's hint."""
    try:
        return measurement_units.resolve(root, named).key
    except measurement_units.UnitError:
        return None
