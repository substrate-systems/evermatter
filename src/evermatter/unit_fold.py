"""Seal the unit-edge and alias changes of the existing duplicate fold."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Mapping
from contextlib import closing
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import get_type_hints

from . import context_refs, fold_leaf, semantic_index, semantic_units
from .governance.principal import effective_principal
from .vault_store import mode, read, rederive, relationships, unit_anchors


@dataclass(slots=True)
class Projection:
    """Only the changes earlier folds of the same sealed plan make to the shared graph."""

    identities: dict[relationships.UnitLocator, relationships.UnitIdentity] = field(default_factory=dict)
    edges: dict[str, relationships.Relationship | None] = field(default_factory=dict)


def _units(document: semantic_units.SemanticUnitDocument) -> dict[str, semantic_units.SemanticUnit]:
    counts = Counter(unit.anchor for unit in document.units if unit.anchor)
    return {unit.anchor: unit for unit in document.units if unit.anchor and counts[unit.anchor] == 1 and unit.unit_ref}


def _edge_key(edge: relationships.Relationship) -> tuple[str, str, str, str]:
    if edge.target_unit_id is not None:
        return edge.source_unit_id, edge.relation_type, "unit", edge.target_unit_id
    if edge.target_page_ref is not None:
        return edge.source_unit_id, edge.relation_type, "page-ref", edge.target_page_ref
    assert edge.target_page_path is not None
    return edge.source_unit_id, edge.relation_type, "page-path", edge.target_page_path


def _endpoints(
    snapshot: read.StoreSnapshot, path: str, parent: str | None, anchors: set[str], projection: Projection,
) -> dict[str, relationships.UnitIdentity]:
    parent = context_refs.stored(parent)  # Projected identities are keyed by stored locators.
    locators = {(path, anchor, reference) for anchor in anchors for reference in (parent, None)}
    actual = relationships.identities_at(snapshot.connection, locators)
    located = actual | {location: unit for location, unit in projection.identities.items() if location in locators}
    return {
        anchor: found for anchor in anchors
        if (found := located.get((path, anchor, parent)) or located.get((path, anchor, None))) is not None
    }


def _incident(snapshot: read.StoreSnapshot, path: str, ids: set[str], projection: Projection) -> dict[str, relationships.Relationship]:
    with closing(relationships.incident(snapshot.connection, path)) as found:
        active = {edge.relationship.id: edge.relationship for edge in found}
    active = {key: edge for key, edge in active.items() if key not in projection.edges}
    active.update({
        key: edge for key, edge in projection.edges.items() if edge is not None and (
            edge.source_unit_id in ids or edge.target_unit_id in ids or edge.target_page_path == path
        )
    })
    return active


def prepare(
    root: Path, kept_path: str, kept_text: str, copy_path: str, copy_text: str,
    projection: Projection, *, reason: str,
) -> dict | None:
    if not mode.store_mode_for_reads(root):
        return None
    kept = semantic_index.selected_parent_index_state(root, kept_path, source=kept_text)
    copy = semantic_index.selected_parent_index_state(root, copy_path, source=copy_text)
    canonicals, copies = _units(kept.document), _units(copy.document)
    shared = canonicals.keys() & copies.keys()
    with read.snapshot(root) as snapshot:
        tx = snapshot.connection
        if not shared:
            if not tx.execute("SELECT 1 FROM sqlite_schema WHERE name = 'store_unit_ids'").fetchone():
                return None
            if not tx.execute(
                f"SELECT 1 FROM {relationships.unit_source(tx)} WHERE parent_path = ? LIMIT 1", (copy_path,),
            ).fetchone():
                return None
        if rederive.owner_schema_behind(tx, required_version=rederive.UNIT_ANCHORS_OWNER_VERSION):
            raise fold_leaf.refuse(read.DERIVED_BEHIND, "retry after the store has derived its unit identities")
        existing = _endpoints(snapshot, kept_path, kept.parent_ref, set(canonicals), projection)
        old = _endpoints(snapshot, copy_path, copy.parent_ref, set(copies), projection)
        old_links = _incident(snapshot, copy_path, {unit.id for unit in old.values()}, projection)
        current = _incident(snapshot, kept_path, {unit.id for unit in existing.values()}, projection)
        unmatched = {unit.id for name, unit in old.items() if name not in shared}
        if any(edge.source_unit_id in unmatched or edge.target_unit_id in unmatched for edge in old_links.values()):
            raise fold_leaf.refuse("CURATION_STEP_INVALID", "the copy has a related unit without the same anchor on the kept page")
        identities = []
        aliases = {}
        stable = {}
        for name in sorted(shared):
            current_unit = existing.get(name)
            if current_unit is None:
                current_unit = relationships.UnitIdentity(uuid.uuid4().hex, kept_path, name, kept.parent_ref)
                identities.append(current_unit)
            aliases[context_refs.stored(copies[name].unit_ref)] = current_unit.id
            if name in old:
                stable[old[name].id] = current_unit.id
        old_aliases = dict(tx.execute(
            "SELECT alias.old_ref, alias.unit_id FROM json_each(?) AS wanted "
            "CROSS JOIN store_unit_aliases AS alias ON alias.unit_id = wanted.value", (json.dumps(list(stable)),),
        ))
        for reference, unit_id in old_aliases.items():
            aliases[reference] = stable[unit_id]
        known = dict(tx.execute(
            "SELECT alias.old_ref, alias.unit_id FROM json_each(?) AS wanted "
            "CROSS JOIN store_unit_aliases AS alias ON alias.old_ref = wanted.value", (json.dumps(list(aliases)),),
        ))

    replacements = {
        edge.id: replace(
            edge, source_unit_id=stable.get(edge.source_unit_id, edge.source_unit_id),
            target_unit_id=stable.get(edge.target_unit_id, edge.target_unit_id),
            target_page_path=kept_path if edge.target_page_path == copy_path else edge.target_page_path,
            target_page_ref=kept.parent_ref if edge.target_page_path == copy_path else edge.target_page_ref,
        ) for edge in old_links.values()
    }
    replacements = {key: edge for key, edge in replacements.items() if edge != old_links[key]}
    known_edges = {_edge_key(edge): edge.id for edge in (current | old_links).values() if edge.id not in replacements}
    added = []
    retired = []
    undo = []
    for original, replacement in sorted(replacements.items()):
        key = _edge_key(replacement)
        successor = known_edges.get(key)
        if successor is None:
            successor = uuid.uuid4().hex
            known_edges[key] = successor
            added.append(replace(replacement, id=successor))
        retired.append(relationships.Retirement(original, successor))
        undo.append(replace(old_links[original], id=uuid.uuid4().hex))
    bindings = tuple(
        unit_anchors.AliasRebinding(ref, known.get(ref), unit_id)
        for ref, unit_id in sorted(aliases.items()) if known.get(ref) in (None, old_aliases.get(ref))
        and known.get(ref) != unit_id
    )
    if not bindings and not retired:
        return None
    projection.identities.update({unit.locator: unit for unit in identities})
    projection.edges.update({edge.id: None for edge in retired})
    projection.edges.update({edge.id: edge for edge in added})
    return {
        "copy_path": copy_path, "expected_incident": sorted(old_links), "reason": reason,
        "identities": [asdict(unit) for unit in identities], "aliases": [asdict(binding) for binding in bindings],
        "added": [asdict(edge) for edge in added], "retired": [asdict(edge) for edge in retired],
        "undo": [asdict(edge) for edge in undo],
    }


def validate(effect: object, canonical: str, copy: str, where: str) -> None:
    """Accept a sealed graph effect for this exact copy and kept page."""
    # The plan's graph record fields have fixed protocol meanings.
    models = {
        "identities": relationships.UnitIdentity, "aliases": unit_anchors.AliasRebinding,
        "added": relationships.Relationship, "retired": relationships.Retirement,
        "undo": relationships.Relationship,
    }
    if not isinstance(effect, Mapping) or effect.keys() != {*models, "copy_path", "expected_incident", "reason"}:
        raise fold_leaf.invalid(where, "has an invalid folded unit effect")
    if effect["copy_path"] != copy or not isinstance(effect["reason"], str) or not effect["reason"].strip():
        raise fold_leaf.invalid(where, "has an invalid folded unit scope")
    for key, model in models.items():
        expected = {entry.name for entry in fields(model)}
        hints = get_type_hints(model)
        rows = effect[key]
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or row.keys() != expected
            or any(not isinstance(value, hints[name]) for name, value in row.items()) for row in rows
        ):
            raise fold_leaf.invalid(where, "has an invalid folded unit record")
    if any(row["parent_path"] != canonical for row in effect["identities"]):
        raise fold_leaf.invalid(where, "has a folded unit outside the kept page")
    incident = effect["expected_incident"]
    if not isinstance(incident, list) or not all(isinstance(edge, str) and edge for edge in incident):
        raise fold_leaf.invalid(where, "has an invalid folded relationship guard")


def change(effect: Mapping, *, undo: bool) -> relationships.Change:
    aliases = tuple(unit_anchors.AliasRebinding(**row) for row in effect["aliases"])
    return relationships.Change(
        actor=effective_principal().audience_id,
        identities=() if undo else tuple(relationships.UnitIdentity(**row) for row in effect["identities"]),
        added=tuple(relationships.Relationship(**row) for row in effect["undo" if undo else "added"]),
        retired=(tuple(relationships.Retirement(row["id"]) for row in effect["added"]) if undo
                 else tuple(relationships.Retirement(**row) for row in effect["retired"])),
        reason=effect["reason"],
        expected_incident=None if undo else (effect["copy_path"], frozenset(effect["expected_incident"])),
        aliases=tuple(replace(binding, before=binding.after, after=binding.before) for binding in aliases) if undo else aliases,
    )
