"""What the read engine needs to know of the vocabulary to read the units of a page.

``native/read-engine/src/units.rs`` names what it does with each value. Every one comes from the registry or the
constant that Python's own unit read uses, and none is the result of a read (plan D1).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: The status of a label whose definition holds on the pages of some projects or types only.
_SCOPED = "scope_violation"


def wanted(args: Mapping[str, Any]) -> bool:
    """Whether a ``read_page`` call asks for units, so that no other read pays for their vocabulary."""
    options = args.get("options")
    return args.get("part") == "units" or (isinstance(options, Mapping) and options.get("unit_ref") is not None)


def state(root: Path) -> dict[str, Any] | None:
    """The frame's ``state.read.units``, or None where a registry cannot be read or a page selects its own.

    The engine refuses a unit read without it. A caller builds it once for each request, because a save changes the
    registries.
    """
    from . import (
        date_precision,
        entity_types,
        relation_registry,
        semantic_blocks,
        semantic_kinds,
        semantic_labels,
        semantic_language_registry,
        semantic_unit_read,
        semantic_units,
    )
    from .vocabulary import instances
    from .vocabulary.registry import RegistryError

    try:
        if instances.configuration(root) is not None:
            return None
        language = semantic_language_registry.load_registry(root)
        relations = relation_registry.load_registry(root)
        # The engine uses no type. Without them Python cannot look for a unit's stored links and says so, and the engine
        # would not.
        entity_types.load_entity_types(root)
        classes = statuses(root)
    except (RegistryError, OSError, ValueError):
        return None
    headings, scoped = _headings(language)
    categories = {
        label: language.resolve_category(label)
        for label in sorted({*language.core_categories, *language.core_category_aliases,
                             *language.categories, *language.category_aliases})
    }
    return {
        "format": semantic_units.STRUCTURAL_FORMAT,
        "headings": headings,
        "scoped": scoped,
        "title_level": semantic_blocks._TITLE_HEADING_LEVEL,  # noqa: SLF001
        "compact_kind": semantic_kinds.compact_kind(),
        "categories": {label: found.resolved for label, found in categories.items()
                       if found.definition is not None and found.status != _SCOPED},
        "scoped_categories": [label for label, found in categories.items() if found.status == _SCOPED],
        "max_categories": semantic_units.MAX_CATEGORIES,
        "replaces": {
            "labels": [label for label in sorted(_relation_labels(relations))
                       if relations.has_label(label, "replaces")],
            "keys": sorted(relations.keys_with("replaces")),
        },
        "relations": sorted(relations.keys),
        "precisions": {
            key: {"grain": precision.grain, "bound": precision.bound, "applies_to": sorted(precision.applies_to)}
            for key, precision in date_precision.precisions().items()
        },
        "precision": date_precision.default().key,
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
        "statuses": classes,
    }


def _headings(language: Any) -> tuple[dict[str, str], list[str]]:
    """The kind of unit that each heading opens, and the headings that open one only on some pages."""
    from . import semantic_blocks, semantic_language_registry

    known = {*semantic_language_registry._core_heading_aliases(), *language.core_kinds,  # noqa: SLF001
             *language.kinds, *language.heading_aliases, *language._kind_labels()[1],  # noqa: SLF001
             *semantic_blocks._BLOCK_TYPE_ALIASES, *semantic_blocks.BLOCK_TYPES}  # noqa: SLF001
    kinds = {
        heading: semantic_blocks._resolve_block_type(  # noqa: SLF001
            heading, resolver=lambda title: language.resolve_heading(title).resolved)[0]
        for heading in sorted(known)
    }
    return ({heading: kind for heading, kind in kinds.items() if kind is not None},
            [heading for heading, kind in kinds.items()
             if kind is None and language.resolve_heading(heading).status == _SCOPED])


def _relation_labels(relations: Any) -> set[str]:
    core = set(relations.core)
    return {*relations.keys, *relations.aliases, *core, *(f"core.{key}" for key in core)}


def statuses(root: Path) -> dict[str, str] | None:
    """The lifecycle class of every spelling of a page status, or None while the vault's own have a fault or a page
    selects its own."""
    from . import lifecycle_statuses
    from .vocabulary import instances, registry

    try:
        if instances.configuration(root) is not None:
            return None
        snapshot = registry.load(lifecycle_statuses.SPEC, root)
    except (registry.RegistryError, OSError, ValueError):
        return None
    if snapshot.findings:
        return None
    basis = lifecycle_statuses.Basis(root)
    spellings = {registry.token(spelling): spelling for entry in snapshot.entries.values()
                 for spelling in (entry.key, entry.label, *entry.aliases) if spelling}
    classes = {token: basis.classify(spelling).lifecycle_class for token, spelling in sorted(spellings.items())}
    # One that cannot be told now leaves none told: the engine takes a spelling that is not here for one that no registry has.
    return None if None in classes.values() else classes
