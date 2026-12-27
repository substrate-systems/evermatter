"""The ``state.relation_suggest`` part of the read engine's frame: what `suggest-relations` needs to know.

The engine holds no relation, label, field or limit of its own. Each value here comes from the function or constant that
``epistemic_graph.suggest_relations`` uses; ``native/read-engine/src/connect/suggest.rs`` names what it does with each. A
request also carries the ``read``, ``search`` and ``connect`` parts, and the engine refuses when these name other
overlay files.
"""

from __future__ import annotations

import json
import os
import types
from pathlib import Path
from typing import Any


def _constants() -> dict[str, Any]:
    """What no vault changes."""
    from . import relation_queue

    return {
        "unstated": relation_queue.UNSTATED_RELATION_ROUTE,
        "model_warning": "model-backed graph relation suggestions unavailable",
    }


def _registry(root: Path) -> Any:
    """The relation registry of a page, as `relation_queue.RelationFit.registry` reads it."""
    from . import relation_registry

    return relation_registry.load_admitted(root, None) or relation_registry.core_registry()


def _eligible(root: Path) -> dict[str, Any]:
    """What makes a page one that the relation queue reviews (`activation.is_eligible_governed_page`)."""
    from . import note_types
    from . import read_engine_search_state as search_state

    basis = note_types.Basis(root)
    return {
        "types": sorted(basis.keys(note_types.governed_endpoint)),
        # Every spelling of a status whose page is not current.
        "settled": [
            token for token, status in search_state._statuses(root).items()  # noqa: SLF001
            if status.lifecycle_class is not None and not status.live
        ],
    }


def _spellings(registry: Any) -> dict[str, dict[str, Any]]:
    """Each way to write a relation, by the text that `normalize_relation` gives, with what it means."""
    from . import epistemic_graph, relation_registry

    prefixed = [f"{relation_registry.CORE_PREFIX}{key}" for key in registry.core]
    found = {}
    for label in dict.fromkeys((*registry.keys, *registry.aliases, *prefixed)):
        resolved = registry.resolve(label, origin="semantic_relation")
        if resolved.canonical is None or label != relation_registry.normalize_relation(label):
            continue
        found[label] = {
            "means": resolved.canonical,
            "key": registry.definition(label) is not None,
            "listed": label in registry.keys or label in registry.aliases,
            "label": relation_registry.spelling_label(registry, label),
            "bare": registry.is_bare(label),
            # A label that a relation bullet can hold, of a relation that a unit may lift to its page.
            "lifts": resolved.status in epistemic_graph._LIFT_REGISTRY_STATUSES  # noqa: SLF001
            and epistemic_graph._is_writable_relation_label(label),  # noqa: SLF001
        }
    return found


def _scoped(definition: Any) -> bool:
    """Whether the relation holds only between some pages or units."""
    return bool(definition.projects or definition.page_types or definition.source_kinds or definition.target_kinds)


def _meanings(registry: Any) -> dict[str, dict[str, Any]]:
    """Each relation by its key."""
    return {
        definition.key: {
            "parent": definition.parent,
            "family": definition.family,
            "specific": registry.is_specific(definition.key),
            "lifts": registry.has(definition.key, "lifts"),
            "settles": registry.has(definition.key, "settles"),
            "scoped": _scoped(definition),
        }
        for definitions in (registry.core, registry.extensions)
        for definition in definitions.values()
    }


def _questions(root: Path, admitted: tuple) -> dict[str, Any]:
    """Which units are questions: the labels that find them (`_question_label_clause`), then what each one is."""
    from . import semantic_index, semantic_language_registry, semantic_units

    language = semantic_language_registry.load_registry(root)
    trait = "question"
    kinds, categories = set(), set()
    for adapter in (
        semantic_language_registry.core_registry(), *(snapshots["categories"].typed for _instance, snapshots in admitted)
    ):
        plan = semantic_language_registry.unit_query_plan(
            adapter, categories=sorted(adapter.categories_with(trait)), kinds=None,
        )
        categories |= plan.category_labels
        kinds |= plan.category_kind_labels
        kinds |= semantic_language_registry.unit_query_plan(adapter, kinds=sorted(adapter.kinds_with(trait))).kind_labels
    known = {
        *language.core_categories, *language.core_category_aliases, *language.categories, *language.category_aliases,
    }
    meant = {label: language.resolve_category(label) for label in known}
    asks = language.categories_with(trait)
    bounded = {
        label for label, found in meant.items()
        if found.definition is not None
        and (getattr(found.definition, "projects", None) or getattr(found.definition, "page_types", None))
    }
    return {
        "category_labels": sorted(categories),
        "kind_labels": sorted(kinds),
        "kinds": sorted(language.kinds_with(trait)),
        # The same shape as the table that tells the units of a method.
        "units": {
            "categories": sorted(asks),
            "known": sorted(label for label, found in meant.items() if found.status != "unregistered"),
            "labels": sorted(label for label, found in meant.items() if (found.resolved or found.key) in asks),
            "scoped": sorted(bounded),
            "most": semantic_units.MAX_CATEGORIES,
            "parser_version": semantic_index.PARSER_VERSION,
        },
    }


def _graph(root: Path, registry: Any) -> dict[str, Any]:
    """What the makers that read the graph look for."""
    from . import context_refs, epistemic_graph, semantic_index

    view = types.SimpleNamespace(interpretations=semantic_index.Interpretations(root))
    field, relation = epistemic_graph.declared_sources_binding()
    return {
        "scheme": f"{context_refs.SCHEME}://",
        "unit": epistemic_graph.CANDIDATE_KIND,
        "candidate": epistemic_graph.CANDIDATE_STATUS,
        "of_page": "markdown_relation",
        "of_unit": "semantic_relation",
        "field": field,
        "sources": relation,
        "source_labels": sorted(epistemic_graph._labels_of(view, [relation])),  # noqa: SLF001
        "settling_labels": sorted(epistemic_graph._resolution_labels(view)),  # noqa: SLF001
        "spellings": _spellings(registry),
        "meanings": _meanings(registry),
        "questions": _questions(root, view.interpretations.admitted_instances()),
        "shared": 10,
        "rows": epistemic_graph._STRUCTURAL_ROW_LIMIT,  # noqa: SLF001
        "candidates": epistemic_graph._STRUCTURAL_CANDIDATE_LIMIT,  # noqa: SLF001
        "matches": epistemic_graph._STRUCTURAL_EVIDENCE_MATCHES,  # noqa: SLF001
    }


def _menu(root: Path, registry: Any) -> dict[str, Any]:
    """The relations that can stand between two pages, in the order of the registry (`relation_options.ranked_options`)."""
    from . import (
        entity_types,
        note_types,
        relation_endpoints,
        relation_options,
        relation_queue,
        semantic_contract,
        vocabulary_topics,
    )
    from .vault_store import read as store_read
    from .vocabulary import instances

    basis = note_types.Basis(root)
    entities = semantic_contract.entity_type_registry(root)
    page = types.SimpleNamespace(frontmatter={}, page_type=None)
    roles = {key: basis.resolve(key).note_type.role for key in basis.keys(lambda _type: True)}
    kinds = {role: relation_endpoints.PageKind(role) for role in roles.values()}
    of_entity = relation_endpoints.ENTITY_ROLE
    named = {
        held.id for names in (entities.by_id, entities.by_alias, entities.by_folder) for held in names.values()
    }
    kinds |= {f"{of_entity}/{name}": relation_endpoints.PageKind(of_entity, name) for name in named}
    every = relation_options.ranked_options(_Unbounded(registry), None, None, None, limit=None)
    options = {option["key"]: option for option in every}
    relations, tokens = [], {}
    for definition in (*registry.extensions.values(), *registry.core.values()):
        if definition.status != "active" or definition.generic:
            continue
        resolved = registry.resolve(definition.key)
        scoped = _scoped(definition) or (resolved.definition is not None and _scoped(resolved.definition))
        if not scoped and relation_queue._usable_relation(registry, definition.key, page, page) is None:  # noqa: SLF001
            continue
        endpoints = registry.endpoints_of(definition.key)
        sides = None if endpoints is None else [list(endpoints.subject), list(endpoints.object)]
        for token in (token for side in sides or [] for token in side):
            tokens[token] = sorted(
                name for name, kind in kinds.items() if relation_endpoints.fits((token,), kind, entities) is True
            )
        relations.append({
            "option": json.dumps(options[definition.key], ensure_ascii=False, separators=(",", ":")),
            "fallback": registry.has(definition.key, "fallback"),
            "own": definition.endpoints is not None,
            "sides": sides,
            "named": None if sides is None else [list(relation_endpoints.without_wildcards(side)) for side in sides],
            "symmetric": definition.direction == "symmetric",
            "scoped": scoped,
        })
    # A tie puts a relation of the page's own subjects first. No tie exists without the vault's own list of them.
    ties = instances.selected_overlay(root, vocabulary_topics.SPEC)
    shipped = vocabulary_topics.registry.load(vocabulary_topics.SPEC, None).entries
    folder_tokens: dict[str, str] = {}
    for folder, held in entities.by_folder.items():
        folder_tokens.setdefault(entity_types.normalize_entity_token(folder), held.id)
    return {
        "most": relation_options.MAX_OPTIONS,
        "roles": roles,
        "entity": of_entity,
        "entity_field": "entity_type",
        "entity_names": {
            token: held.id for names in (entities.by_alias, entities.by_id) for token, held in names.items()
        },
        "entity_folders": {folder: held.id for folder, held in entities.by_folder.items()},
        "entity_folder_tokens": folder_tokens,
        "tokens": tokens,
        "relations": relations,
        "tied": bool(shipped) or not store_read.serves_many(root, [ties])[ties],
        "ties": ties,
        # nosemgrep: ep-word-set -- the fields that give a page its subjects, by name
        "tie_fields": ["topics", "project", "projects"],
    }


class _Unbounded:
    """A registry whose relations join any two pages, so that the ranking writes each of them as an option."""

    def __init__(self, registry: Any) -> None:
        self._registry = registry

    def __getattr__(self, name: str) -> Any:
        return getattr(self._registry, name)

    def endpoints_of(self, _key: str) -> None:
        return None


def _nearest(root: Path) -> dict[str, Any]:
    """What `corpus_aware._best_cosine_per_file` compares vectors with, and whether this process has it at hand."""
    from . import embeddings, index_paths, readiness, recall_space, text_scripts

    off = bool(os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS")) or readiness.should_defer("embeddings")
    return {
        "off": off,
        # Without a resident encoder or matrix the sweep leaves its candidates out. The walk of a whole vault is not ported.
        "ready": not off
        and embeddings._MODEL is not None  # noqa: SLF001
        and recall_space.selected_model() in (None, embeddings.MODEL_NAME)
        and index_paths.index_scope() == "kb"
        and (not readiness.runtime_managed() or embeddings.get_embedding_index(root).resident_matrix() is not None),
        # The `k` of `epistemic_graph._embedding_proximity_candidates`.
        "rows": 10,
        "words": embeddings.MAX_WORDS_PER_CHUNK,
        "letters": embeddings.MAX_UNSPACED_CHARS_PER_CHUNK,
        "unspaced": [[first, last] for first, last, _name, _script in text_scripts.SCRIPTIO_CONTINUA_BLOCKS],
    }


#: What each vault's registries say, with the overlays that they were read from (`read_engine_search_state._KEPT`).
_KEPT: dict[Path, tuple[list[dict[str, str | None]], dict[str, Any]]] = {}


def _registries(root: Path) -> tuple[list[dict[str, str | None]], dict[str, Any]]:
    from . import read_engine_search_state as search_state

    for _attempt in range(search_state._ATTEMPTS):  # noqa: SLF001
        overlays = search_state._overlays(root)  # noqa: SLF001
        kept = _KEPT.get(root)
        if kept is not None and kept[0] == overlays:
            return kept
        registry = _registry(root)
        read = overlays, {
            "eligible": _eligible(root), "graph": _graph(root, registry), "menu": _menu(root, registry),
        }
        if overlays == search_state._overlays(root):  # noqa: SLF001
            _KEPT[root] = read
            return read
    raise search_state.OverlayMoved("a vocabulary overlay changed during each read")


def relation_suggest_frame_state(root: Path) -> dict[str, Any]:
    """The part for a request on the vault at `root`, whose overlays the caller reads for `state.search` too."""
    overlays, registries = _registries(root)
    return {"overlays": overlays, **registries, "nearest": _nearest(root), **_constants()}
