"""What the read engine needs to know of the vocabulary to read the units of a page and the links that the store keeps.

``native/read-engine/src/units.rs`` and ``stored_links.rs`` name what they do with each value. Every one comes from the
registry or the constant that Python's own read uses, and none is the result of a read (plan D1).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

#: The status of a label whose definition holds on the pages of some projects or types only.
_SCOPED = "scope_violation"
#: The registries that `_links` read last, by identity, and what it made of them. A loaded registry never changes.
_last_words: tuple[Any, Any, dict[str, Any]] | None = None


def wanted(args: Mapping[str, Any]) -> bool:
    """Whether a ``read_page`` call asks for units, so that no other read pays for their vocabulary."""
    options = args.get("options")
    return args.get("part") == "units" or (isinstance(options, Mapping) and options.get("unit_ref") is not None)


def state(root: Path) -> dict[str, Any] | None:
    """The frame's ``state.read.units``, or None where a registry cannot be read or a page selects its own."""
    return frame(root, units=True)["units"]


def frame(root: Path, *, units: bool) -> dict[str, Any]:
    """The frame's ``stored_links`` and ``units``. Each is None where a registry cannot be read or a page selects its own.

    The engine then refuses a read of a page with such links, and every read of units. A caller builds this once for each
    request, because a save changes the registries and a day passes.
    """
    from . import entity_types, relation_registry, semantic_language_registry
    from .vocabulary import instances
    from .vocabulary.registry import RegistryError

    nothing = {"stored_links": None, "units": None}
    try:
        if instances.configuration(root) is not None:
            return nothing
        language = semantic_language_registry.load_registry(root)
        relations = relation_registry.load_registry(root)
        # The engine uses no type. Without them Python cannot look for stored links and says so, and the engine would not.
        entity_types.load_entity_types(root)
    except (RegistryError, OSError, ValueError):
        return nothing
    return {"stored_links": _links(language, relations), "units": _units(root, language, relations) if units else None}


def _links(language: Any, relations: Any) -> dict[str, Any]:
    from . import date_precision, relation_registry, unit_edges
    from .vault_store import derivation

    global _last_words
    kept = _last_words
    if kept is None or kept[0] is not language or kept[1] is not relations:
        kept = _last_words = language, relations, {
            "opens": _opens(language),
            # The rank of a link that starts on the page, and of one that ends there, as Python's own read takes it.
            "relations": {
                kind: [unit_edges.stored_link_tier(relations, kind, outgoing=outgoing, dates={})
                       for outgoing in (True, False)]
                for kind in sorted({*relations.core, *relations.extensions})
            },
            "ended": relation_registry.ENDED_TIER,
            "precisions": _precisions(),
            "precision": date_precision.default().key,
        }
    return {
        **kept[2],
        "listed": unit_edges.PAGE_LINK_LIMIT,
        "rest": unit_edges.rest_rules(),
        "unchecked": unit_edges.PAGE_LINKS_UNCHECKED,
        "limit_ms": round(derivation.READ_WAIT_SECONDS * 1000),
        "today": date.today().isoformat(),
    }


def _precisions() -> dict[str, dict[str, Any]]:
    from . import date_precision

    return {
        key: {"grain": precision.grain, "bound": precision.bound, "applies_to": sorted(precision.applies_to)}
        for key, precision in date_precision.precisions().items()
    }


def _units(root: Path, language: Any, relations: Any) -> dict[str, Any] | None:
    from . import (
        semantic_blocks,
        semantic_kinds,
        semantic_labels,
        semantic_unit_read,
        semantic_units,
    )
    from .vocabulary.registry import RegistryError

    try:
        statuses = _statuses(root)
    except (RegistryError, OSError, ValueError):
        return None
    categories = {
        label: language.resolve_category(label)
        for label in sorted({*language.core_categories, *language.core_category_aliases,
                             *language.categories, *language.category_aliases})
    }
    return {
        "opens": _opens(language),
        "categories": {label: found.resolved for label, found in categories.items()
                       if found.definition is not None and found.status != _SCOPED},
        "scoped_categories": [label for label, found in categories.items() if found.status == _SCOPED],
        "max_categories": semantic_units.MAX_CATEGORIES,
        "replaces": {
            "labels": [label for label in sorted(_relation_labels(relations))
                       if relations.has_label(label, "replaces")],
            "keys": sorted(relations.keys_with("replaces")),
        },
        "precisions": _precisions(),
        "rows": list(semantic_blocks.GOVERNED_UNIT_METADATA_KEYS),
        "belief_rows": list(semantic_blocks.BELIEF_UNIT_METADATA_KEYS),
        "labels": {
            row: dict(language._labels(registry)[1])  # noqa: SLF001 -- the index that `resolve_label` reads
            for row, registry in (
                ("verdict", semantic_labels.VERDICTS), ("credence", semantic_labels.BELIEF_LEVELS),
                ("modality", semantic_labels.MODALITIES), ("inference_mode", semantic_labels.INFERENCE_MODES),
            )
        },
        "kinds": {trait: sorted(language.kinds_with(trait)) for trait in sorted(semantic_kinds.KIND_TRAITS)},
        "context": semantic_unit_read.PARENT_CONTEXT_MAX_CHARS,
        "statuses": statuses,
    }


def _opens(language: Any) -> dict[str, Any]:
    """What opens a unit: the kind that each heading names, and the headings that name one only on some pages."""
    from . import semantic_blocks, semantic_kinds, semantic_language_registry, semantic_units

    known = {*semantic_language_registry._core_heading_aliases(), *language.core_kinds,  # noqa: SLF001
             *language.kinds, *language.heading_aliases, *language._kind_labels()[1],  # noqa: SLF001
             *semantic_blocks._BLOCK_TYPE_ALIASES, *semantic_blocks.BLOCK_TYPES}  # noqa: SLF001
    kinds = {
        heading: semantic_blocks._resolve_block_type(  # noqa: SLF001
            heading, resolver=lambda title: language.resolve_heading(title).resolved)[0]
        for heading in sorted(known)
    }
    return {
        "format": semantic_units.STRUCTURAL_FORMAT,
        "headings": {heading: kind for heading, kind in kinds.items() if kind is not None},
        "scoped": [heading for heading, kind in kinds.items()
                   if kind is None and language.resolve_heading(heading).status == _SCOPED],
        "title_level": semantic_blocks._TITLE_HEADING_LEVEL,  # noqa: SLF001
        "compact_kind": semantic_kinds.compact_kind(),
    }


def _relation_labels(relations: Any) -> set[str]:
    core = set(relations.core)
    return {*relations.keys, *relations.aliases, *core, *(f"core.{key}" for key in core)}


def _statuses(root: Path) -> dict[str, str] | None:
    """The lifecycle class of every spelling of a page status, or None while the vault's own have a fault."""
    from . import lifecycle_statuses
    from .vocabulary import registry

    snapshot = registry.load(lifecycle_statuses.SPEC, root)
    if snapshot.findings:
        return None
    basis = lifecycle_statuses.Basis(root)
    spellings = {spelling for entry in snapshot.entries.values()
                 for spelling in (entry.key, entry.label, *entry.aliases) if spelling}
    return {registry.token(spelling): basis.classify(spelling).require() for spelling in sorted(spellings)}
