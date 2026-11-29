"""Initialize class facts for pages that predate authorized citation bindings."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from itertools import chain
from pathlib import Path
from sqlite3 import Connection

from .. import epistemic_graph, page_fields, semantic_index, sensitivity_classes, source_taxonomy
from ..vocabulary import instances
from . import derivation, lineage_bindings, lineage_pending, page_lifetimes, page_sensitivity

_INHERITS = "inherits_sensitivity"


def seed_missing(
    tx: Connection, root: Path, paths: Sequence[str], *,
    parsed: Mapping[str, semantic_index.SemanticParentIndexState | None] | None = None,
    selection: instances.DefinitionsSelection | None = None,
) -> None:
    """Seed unbound canonical Markdown and leave owned lineage for its derivation intent."""
    if not paths:
        return
    selected = selection or instances.DefinitionsSelection(root, ("categories", "relations"))
    for start in range(0, len(paths), derivation.BATCH_PAGES):
        _seed_batch(tx, root, paths[start:start + derivation.BATCH_PAGES], parsed or {}, selected)


def _seed_batch(
    tx: Connection, root: Path, paths: Sequence[str],
    parsed: Mapping[str, semantic_index.SemanticParentIndexState | None], selection: instances.DefinitionsSelection,
) -> None:
    missing = dict(tx.execute(
        "SELECT page.path, page.sha256 FROM json_each(?) AS wanted "
        "CROSS JOIN store_page_lifetimes AS held ON held.path = wanted.value "
        "CROSS JOIN store_pages AS page INDEXED BY store_pages_meta ON page.path = held.path "
        "WHERE NOT EXISTS (SELECT 1 FROM page_sensitivity AS prior WHERE prior.identity = held.identity)",
        (json.dumps([path for path in paths if epistemic_graph._is_graph_page(path)]),),
    ))
    if not missing:
        return
    pages = page_lifetimes.by_path(tx, list(missing))
    identities = [page.identity for page in pages.values()]
    owned = lineage_pending.pending_members(tx, identities) | {
        binding.dependent for binding in lineage_bindings.current(tx, identities)
    }
    needed = {path: page for path, page in pages.items() if page.identity not in owned}
    reload = set()
    for path in needed:
        state = parsed.get(path)
        if path not in parsed or (state is not None and (state.path != path or state.parent_source_hash != missing[path])):
            reload.add(path)
    raw = dict(tx.execute(
        "SELECT page.path, page.body FROM json_each(?) AS wanted "
        "CROSS JOIN store_pages AS page ON page.path = wanted.value",
        (json.dumps(sorted(reload)),),
    ))
    results = []
    for path, page in needed.items():
        state = parsed.get(path) if path not in reload else None
        if path in raw:
            try:
                state = semantic_index.current_parent_index_state(root, path, source=raw[path].decode("utf-8"))
            except UnicodeError:
                state = None
        classes = classes_for_unbound_page(root, state, selection) if state is not None else None
        results.append(page_sensitivity.Result(page.stamp, classes))
    page_sensitivity.seed_missing(tx, results)


def classes_for_unbound_page(
    root: Path, state: semantic_index.SemanticParentIndexState, selection: instances.DefinitionsSelection,
) -> page_sensitivity.Classes | None:
    """Prove local classes only when the legacy page has no unverified derivation claim.

    The selected Markdown interpretation supplies authored relations. Graph resolution is
    never evidence of the authority that originally admitted a legacy citation.
    """
    if state.candidates is None:
        return None
    fields = state.frontmatter
    try:
        definitions = selection.page_definitions(state.path, dict(fields))
    except (OSError, ValueError):
        return None
    registry = definitions.snapshots["relations"].typed
    if any(binding.direction == "forward" and registry.has(binding.relation, _INHERITS)
           and epistemic_graph._frontmatter_links(fields.get(field))
           for field, binding in registry.frontmatter_fields().items()):
        return None
    if (fields.get("source_type") == source_taxonomy.EPISODE_KIND
            and epistemic_graph._frontmatter_links(fields.get("about"))):
        return None

    selected = semantic_index.interpret_admitted_parent(state, definitions)
    authored = chain(
        selected.document.note_relations, chain.from_iterable(unit.relations for unit in selected.document.units),
    )
    for relation in authored:
        resolved = registry.resolve(relation.kind, origin="semantic_relation")
        if relation.target and registry.has(resolved.canonical or "", _INHERITS):
            return None

    local = local_fields(root, fields)
    if local is None:
        return None
    own, floor, mask = local
    return page_sensitivity.Classes(own | (floor - mask), frozenset())


def local_fields(
    root: Path, fields: Mapping[str, object],
) -> tuple[frozenset[str], frozenset[str], frozenset[str]] | None:
    """Read the three authored class sets through the active class registry."""
    try:
        own = frozenset(sensitivity_classes.validated(root, fields.get(sensitivity_classes.FIELD)))
        floor = frozenset(sensitivity_classes.validated(root, fields.get(page_fields.INHERITED_SENSITIVITY_FIELD)))
        mask = frozenset(sensitivity_classes.validated(root, fields.get(sensitivity_classes.MASK_FIELD)))
    except sensitivity_classes.SensitivityError:
        return None
    return own, floor, mask
