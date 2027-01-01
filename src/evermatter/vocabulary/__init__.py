"""Configurable vocabulary: shipped packs, vault overlays and one registry contract.

`registry` holds the loader, the delta rules and the snapshot identity every
registry shares. Each registry module declares one `RegistrySpec` next to the
adapter for its overlay grammar; `registry_specs` collects them in the order
the bootstrap and `schema_memory` present them.
"""

from __future__ import annotations

from collections.abc import Mapping

from .registry import (
    Entry,
    RegistryError,
    RegistrySpec,
    Snapshot,
    clear_cache,
    invalidate,
    load,
)

__all__ = [
    "Entry",
    "RegistryError",
    "RegistrySpec",
    "Snapshot",
    "clear_cache",
    "invalidate",
    "load",
    "registry_spec",
    "registry_specs",
]


def registry_specs() -> Mapping[str, RegistrySpec]:
    """Every vocabulary registry, keyed by its `schema_memory` subject."""
    from .. import (
        capture_dates,
        category_ties,
        document_forms,
        entity_types,
        homes,
        lifecycle_statuses,
        measurement_units,
        note_types,
        page_fields,
        planning_values,
        relation_registry,
        relationship_roles,
        semantic_language_registry,
        sensitivity_classes,
        source_formats,
        source_taxonomy,
        speech_terms,
        sync_providers,
        topic_carriers,
        vocabulary_topics,
    )

    return {
        spec.name: spec
        for spec in (
            entity_types.SPEC,
            relation_registry.SPEC,
            source_taxonomy.KIND_SPEC,
            source_taxonomy.DOMAIN_SPEC,
            document_forms.SPEC,
            semantic_language_registry.CATEGORY_SPEC,
            semantic_language_registry.KIND_SPEC,
            *semantic_language_registry.LABEL_SPECS.values(),
            lifecycle_statuses.SPEC,
            planning_values.SPEC,
            note_types.SPEC,
            homes.SPEC,
            topic_carriers.SPEC,
            vocabulary_topics.SPEC,
            category_ties.KIND_SPEC,
            category_ties.SPEC,
            sync_providers.SPEC,
            measurement_units.SPEC,
            capture_dates.SPEC,
            page_fields.SPEC,
            source_formats.SPEC,
            sensitivity_classes.SPEC,
            relationship_roles.SPEC,
            speech_terms.SPEC,
        )
    }


def registry_spec(name: str) -> RegistrySpec:
    specs = registry_specs()
    try:
        return specs[name]
    except KeyError:
        raise RegistryError(
            f"UNKNOWN_REGISTRY: {name!r}; registries are {', '.join(specs)}"
        ) from None
