"""Which pages a page image claims to derive from (OpenSpec propagate-sensitivity-through-derivation, D5).

A claim is a forward frontmatter field mapped to a relation with `inherits_sensitivity`, or an authored
note or unit relation with that behaviour. The selected registry decides both, so no source kind or
relation name is fixed here. A claim key is the syntactic reference the bytes hold, normalized, so the
store can compare a page's claims with its live bindings from the bytes alone.
"""

from __future__ import annotations

import unicodedata
from itertools import chain

from .. import epistemic_graph, semantic_index

INHERITS = "inherits_sensitivity"


def key(reference: str) -> str:
    """The claim key of one reference: the target alone, NFC and casefolded; a memory ref verbatim."""
    cleaned = reference.strip()
    if cleaned.startswith("[[") and cleaned.endswith("]]"):
        cleaned = cleaned[2:-2].strip()
    if "://" in cleaned:
        # A canonical memory ref is an identifier, compared byte for byte.
        return cleaned
    cleaned = cleaned.split("|", 1)[0].split("#", 1)[0].strip()
    return unicodedata.normalize("NFC", cleaned).casefold()


def claims(state: semantic_index.SemanticParentIndexState, definitions) -> frozenset[str]:
    """Every claim key the page image holds under the page's selected definitions."""
    fields = state.frontmatter
    registry = definitions.snapshots["relations"].typed
    found = {
        key(link)
        for field, binding in registry.frontmatter_fields().items()
        if binding.direction == "forward" and registry.has(binding.relation, INHERITS)
        for link in epistemic_graph._frontmatter_links(fields.get(field))
    }
    selected = semantic_index.interpret_admitted_parent(state, definitions)
    authored = chain(
        selected.document.note_relations, chain.from_iterable(unit.relations for unit in selected.document.units),
    )
    for relation in authored:
        resolved = registry.resolve(relation.kind, origin="semantic_relation")
        if relation.target and registry.has(resolved.canonical or "", INHERITS):
            found.add(key(relation.target))
    found.discard("")
    return frozenset(found)
