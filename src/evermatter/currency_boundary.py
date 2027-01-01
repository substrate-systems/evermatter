"""The days on which a served unit's currency changes, for a cache that keeps it until then."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from . import date_precision, relation_registry, semantic_units, working_set_currency


def unit_provenance(unit: semantic_units.SemanticUnit, *, registry: relation_registry.RelationRegistry | None) -> dict[str, Any]:
    """The authored currency fields of a unit and the targets of its `supersedes` relations, as a served item carries them.

    The language schema fixes the three date fields and the two precision rows beside the `as_of` and `until`
    dates; the relation families come from the registry.
    """
    return {
        **date_precision.stated(unit),
        **({"check_by": unit.check_by} if unit.check_by else {}),
        "supersedes_targets": working_set_currency.relation_targets(
            [relation.to_dict() for relation in unit.relations], registry=registry,
        ),
    }


def boundaries(provenance: Mapping[str, Any], *, today: date) -> list[date]:
    """The days after `today` on which the authored `as_of`, `until` or `check_by` of a unit changes its currency."""
    found: list[date] = []
    if value := provenance.get("as_of"):
        try:
            started = date.fromisoformat(str(value)[:10])
        except ValueError:
            started = today
        if started > today:
            found.append(started)
    if value := provenance.get("until"):
        boundary = date_precision.history_start(value, provenance.get("until_precision"))
        if boundary is not None and boundary > today:
            found.append(boundary)
    if value := provenance.get("check_by"):
        authored = date.fromisoformat(value)
        # An exact date is overdue the following day; the last day of the calendar has none, so never.
        if authored < date.max and (boundary := authored + timedelta(days=1)) > today:
            found.append(boundary)
    return found
