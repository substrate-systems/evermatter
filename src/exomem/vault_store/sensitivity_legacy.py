"""Initialize class facts for pages that predate authorized citation bindings."""

from __future__ import annotations

from itertools import chain
from pathlib import Path

from .. import epistemic_graph, page_fields, semantic_index, sensitivity_classes, source_taxonomy
from ..vocabulary import instances
from . import page_sensitivity

_INHERITS = "inherits_sensitivity"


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

    try:
        own = frozenset(sensitivity_classes.validated(root, fields.get(sensitivity_classes.FIELD)))
        floor = frozenset(sensitivity_classes.validated(root, fields.get(page_fields.INHERITED_SENSITIVITY_FIELD)))
        mask = frozenset(sensitivity_classes.validated(root, fields.get("sensitivity_mask")))
    except sensitivity_classes.SensitivityError:
        return None
    return page_sensitivity.Classes(own | (floor - mask), frozenset())
