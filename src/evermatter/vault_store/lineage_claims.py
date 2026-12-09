"""Which pages a page image claims to derive from (OpenSpec propagate-sensitivity-through-derivation, D5).

A claim is a forward frontmatter field mapped to a relation with `inherits_sensitivity`, or an authored
note or unit relation with that behaviour. The selected registry decides both, so no source kind or
relation name is fixed here. A claim key is the syntactic reference the bytes hold, normalized, so the
store can compare a page's claims with its live bindings from the bytes alone.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from itertools import chain

from .. import context_refs, epistemic_graph, semantic_index

INHERITS = "inherits_sensitivity"
#: Raise when `key` normalizes a reference differently, so every proof derives again under the new keys.
#: 2: a memory ref takes its stored scheme, so either spelling of one reference is one claim.
KEY_VERSION = 2


def key(reference: str) -> str:
    """The claim key of one reference: the target alone, NFC and casefolded; a memory ref verbatim."""
    cleaned = reference.strip()
    if cleaned.startswith("[[") and cleaned.endswith("]]"):
        cleaned = cleaned[2:-2].strip()
    if "://" in cleaned:
        # A canonical memory ref is an identifier, compared byte for byte in the stored scheme
        # (`context_refs.stored`), so a ref written in either scheme names the same claim.
        return context_refs.stored(cleaned)
    cleaned = cleaned.split("|", 1)[0].split("#", 1)[0].strip()
    return unicodedata.normalize("NFC", cleaned).casefold()


def claims(state: semantic_index.SemanticParentIndexState, definitions) -> frozenset[str]:
    """Every claim key the page image holds under the page's selected definitions."""
    return frozenset(spellings(state, definitions))


def spellings(state: semantic_index.SemanticParentIndexState, definitions) -> dict[str, str]:
    """Each claim key the page image holds, with the reference as the page writes it.

    A key is casefolded, so it compares claims; only the written reference resolves a path-form link exactly.
    """
    fields = state.frontmatter
    registry = definitions.snapshots["relations"].typed
    found: dict[str, str] = {}
    for field, binding in registry.frontmatter_fields().items():
        if binding.direction == "forward" and registry.has(binding.relation, INHERITS):
            for link in epistemic_graph._frontmatter_links(fields.get(field)):
                found.setdefault(key(link), link)
    selected = semantic_index.interpret_admitted_parent(state, definitions)
    authored = chain(
        selected.document.note_relations, chain.from_iterable(unit.relations for unit in selected.document.units),
    )
    for relation in authored:
        resolved = registry.resolve(relation.kind, origin="semantic_relation")
        if relation.target and registry.has(resolved.canonical or "", INHERITS):
            found.setdefault(key(relation.target), relation.target)
    found.pop("", None)
    return found


def rule(registry) -> dict[str, list]:
    """What decides a page's claims under one relations snapshot: the relations with the behaviour (an
    extension through its parent), their forward frontmatter fields and the aliases that name them."""
    keys = registry.keys_with(INHERITS)
    return {
        "relations": sorted(keys),
        "fields": sorted(field for field, binding in registry.frontmatter_fields().items()
                         if binding.direction == "forward" and binding.relation in keys),
        "aliases": sorted([alias, target] for alias, target in registry.aliases.items() if target in keys),
    }


def rule_digest(root) -> str:
    """The claim rule of every instance this vault selects from, as one digest.

    A page's definitions come from its instance, so a change in any instance's rule re-derives every
    proof; the rule changes rarely, and only the owner may change it under a class policy.
    """
    from ..vocabulary import instances

    selection = instances.DefinitionsSelection(root, ("relations",), server_side=True)
    try:
        document = selection.configuration()
    except instances.AssignmentRequired:
        document = None
    scopes = (None,) if document is None else (None, *sorted(document["private"]))
    parts: list[object] = [KEY_VERSION]
    for scope in scopes:
        try:
            parts.append([scope, rule(selection.snapshot("relations", scope).typed)])
        except instances.RegistryError as error:
            parts.append([scope, type(error).__name__])
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
