"""The ``recurring`` part of ``state.audit`` in the read engine's frame: subjects, roles and names that recur.

The checks stand in ``native/read-engine/src/audit/recurring.rs``. Each value comes from the registry, constant or
function that Python's own check uses, so the engine holds no vocabulary of its own.
"""

from __future__ import annotations

import datetime as dt
import unicodedata
from collections.abc import Collection
from pathlib import Path
from typing import Any

#: The two families that one pass over the trials gives.
_ROLES = ("artifact_role_promotion", "transient_state_review")

#: What ``recurring.rs`` answers.
CATEGORIES = frozenset({"collection_candidate", "entity_recurrence", *_ROLES})

#: The categories that also read what the collections claim, which the ``outcomes`` part holds.
OF_RECORDS = frozenset({"collection_candidate"})


def recurring_state(root: Path, categories: Collection[Any] | None = None) -> dict[str, Any]:
    """The part of each check that the categories name, or of every check without them."""
    def is_wanted(*names: str) -> bool:
        return categories is None or any(name in categories for name in names)

    return {
        "subjects": _subjects(root) if is_wanted(*OF_RECORDS) else None,
        "roles": _roles(root) if is_wanted(*_ROLES) else None,
        "names": _names(root) if is_wanted("entity_recurrence") else None,
    }


def _subjects(root: Path) -> dict[str, Any]:
    from . import collection_candidate as candidates
    from . import record_governance

    return {
        "fewest_pages": candidates.SPREAD_MIN_PAGES,
        "fewest_dates": candidates.DATES_MIN,
        "span_days": candidates.SPAN_MIN_DAYS,
        "fewest_states": candidates.STATE_UNITS_MIN,
        "fewest_identities": candidates.IDENTITIES_MIN,
        # As `collection_candidate.detect` has it.
        "identity_pages": 2,
        "most_terms": candidates.MAX_DOMAIN_TERMS,
        "most_evidence": candidates.MAX_EVIDENCE_UNITS,
        "most_share": candidates.MAX_TERM_UNIT_SHARE,
        "share_population": candidates.UNIT_SHARE_MIN_POPULATION,
        "fewest_claims": record_governance.MIN_CLAIM_TERMS,
        "barred": sorted({
            *candidates.BREADTH_TAGS, *candidates.FUNCTION_WORDS, *candidates.STATE_LEXEMES,
            *map(candidates._canonical_term, candidates.CORE_CATEGORIES),  # noqa: SLF001
        }),
        "states": list(candidates.STATE_LEXEMES),
        "money": candidates._CURRENCY.pattern,  # noqa: SLF001
        "projects": _projects(root),
        "undated": dt.date.min.isoformat(),
    }


def _roles(root: Path) -> dict[str, Any]:
    from . import (
        access,
        activation,
        artifact_role_state,
        note_types,
        read_engine_suggest_state,
        read_engine_unit_state,
    )
    from . import artifact_role_review as sensor

    basis = note_types.Basis(root)

    def types(predicate: note_types.Predicate) -> list[str]:
        return sorted(key for key in basis.keys(predicate) if basis.selects(key, predicate))

    return {
        "unicode": unicodedata.unidata_version,
        # A page that nobody may write holds no candidate, so a file that makes one read-only refuses.
        "access": read_engine_suggest_state._access(root),  # noqa: SLF001
        "append_only": sorted(area.casefold() for area in access.append_only_areas()),
        # As `activation.structurally_placed` has them.
        "left_out": ["index.md", "log.md"],
        "broad_endings": list(activation.BREADTH_SLUG_SUFFIXES),
        "broad_tags": sorted(activation.BREADTH_TAGS),
        "statuses": read_engine_unit_state.statuses(root),
        "trials": types(note_types.trial),
        "captured": types(note_types.captured_source),
        "compiled": types(note_types.compiled),
        # As `artifact_role_state._covers` has it.
        "synthesis_home": "research-note",
        "units": read_engine_unit_state.state(root),
        "most_units": sensor.MAX_UNITS,
        "most_text": sensor.MAX_UNIT_CHARS,
        "most_edges": artifact_role_state.MAX_EDGES,
        "most_evidence": sensor.MAX_EVIDENCE,
        "most_candidates": sensor.MAX_CANDIDATES,
        "undated": dt.date.min.isoformat(),
        "lexicon": {
            "version": sensor.PREDICATE_VERSION,
            "reusable": list(sensor.REUSABLE_CUES),
            "success": list(sensor.SUCCESS_CUES),
            "synthesis": list(sensor.SYNTHESIS_CUES),
            "exclusions": sorted(sensor.EXCLUSIONS),
            "historical": list(sensor.HISTORICAL),
            "stopwords": sorted(sensor.STOPWORDS),
            "pending": sensor._PENDING.pattern,  # noqa: SLF001
            "result_label": sensor._RESULT_LABEL.pattern,  # noqa: SLF001
            "episode": sensor._EPISODE.pattern,  # noqa: SLF001
            **ROLE_WORDS,
        },
    }


#: What `artifact_role_review` writes inside its functions. `native/test_audit_recurring_parity.py` compares each with
#: the text of that module.
ROLE_WORDS: dict[str, Any] = {
    "ahead": ["future"],
    "result_title": r"(?:result|outcome)\s*[:—-]\s*(.+)",
    "episode_label": r"\b(?:trial|run|batch)\s+(\S+)",
    "label": r"[\w-]+[.,:;!?]?",
    "procedures": ["procedure", "technique"],
    "outcomes": ["result", "outcome"],
    "syntheses": ["finding", "inference", "synthesis"],
}


def _projects(root: Path) -> dict[str, Any] | None:
    """The projects' names as subjects, with the digest of the registry that they came from."""
    from . import collection_candidate
    from . import read_engine_audit_fields_state as fields

    projects = fields._projects(root)  # noqa: SLF001 -- the one reading of the registry that the audit sends
    return projects and {
        "sources": projects["sources"],
        "keys": sorted(map(collection_candidate._canonical_term, projects["keys"])),  # noqa: SLF001
    }


def _names(root: Path) -> dict[str, Any]:
    from . import entity_recurrence as sensor
    from . import (
        find_corpus,
        lifecycle_statuses,
        markdown_relations,
        note_types,
        read_engine_suggest_state,
        read_engine_unit_state,
        vault,
    )

    statuses = read_engine_unit_state.statuses(root)
    classes = sorted(set((statuses or {}).values()))
    return {
        "unicode": unicodedata.unidata_version,
        # A folder that nobody may write makes a link into it a path, so a file that names one refuses.
        "access": read_engine_suggest_state._access(root),  # noqa: SLF001
        "curated": list(vault.CURATED_TREES),
        "statuses": statuses,
        "counted": [name for name in classes if lifecycle_statuses.Classification(name).recurrence_evidence],
        "navigation": sorted(find_corpus.NAVIGATION_BASENAMES),
        "registry": _entity_types(root),
        "hubs": list(note_types.entity_hub_keys()),
        "relations": sorted(markdown_relations.RELATION_TYPES),
        "fewest_linking": sensor.WIKILINK_SPREAD_MIN_PAGES,
        "fewest_pages": sensor.SPREAD_MIN_PAGES,
        "fewest_origins": sensor.ORDINARY_MIN_ORIGINS,
        "fewest_facets": sensor.ORDINARY_MIN_FACETS,
        "most_near": sensor.MAX_NEAR_MATCHES,
        "most_contexts": sensor.MAX_CONTEXT_SAMPLES,
        "most_facets": sensor.MAX_FACET_SAMPLES,
        "most_origins": sensor.MAX_ORIGIN_SAMPLES,
        "batch": sensor.HYDRATION_BATCH_SIZE,
        "most_components": sensor.MAX_INCOMPATIBLE_COMPONENT_SAMPLES,
        "most_values": sensor.MAX_COMPONENT_VALUE_SAMPLES,
        "most_taxonomy": sensor.MAX_TAXONOMY_SAMPLES,
        "unresolved": sensor.REASON_UNRESOLVED_IDENTITY_RECURS,
        "ordinary": sensor.REASON_ORDINARY_IDENTITY_RECURS,
        "witnesses": sorted(sensor.IDENTITY_WITNESS_FRAMES),
        "grammar": {
            "version": sensor.GRAMMAR_VERSION,
            "digest": sensor.PREDICATE_TABLE_DIGEST,
            **{name: dict(table) for name, table in sensor.PREDICATE_TABLE.items()},
            "stopwords": sorted(sensor._SPAN_STOPWORDS),  # noqa: SLF001
            "pronouns": sorted(sensor._PRONOUNS),  # noqa: SLF001
            "days": [shape.pattern for shape in sensor._EXACT_DATETIME_SHAPES],  # noqa: SLF001
        },
        **NAME_WORDS,
    }


#: What `entity_recurrence` and `audit._entity_recurrence_finding` write inside their functions, compared as `ROLE_WORDS`
#: is.
NAME_WORDS: dict[str, Any] = {
    "articles": ["a", "an", "the"],
    "speakers": ["i", "we"],
    "active": "active",
    # As `source_closure._eligible_path` has them.
    "captures": ["Sources/", "Evidence/"],
    "sessions": ["session_ref", "session", "conversation_ref", "thread_ref"],
    "memberships": ["membership.", "work.", "attendance.", "field.membership"],
    "most_resolutions": 8,
}


def _entity_types(root: Path) -> dict[str, Any] | None:
    """What a page of an entity is filed as, and the nouns that tell of each type. None as for `_projects`."""
    from . import entity_recurrence, entity_types, read_engine_audit_fields_state, vault

    paths = read_engine_audit_fields_state._overlays(root, entity_types.SPEC)  # noqa: SLF001
    if paths is None:
        return None

    def build() -> dict[str, Any]:
        registry = entity_types.load_entity_types(root)
        token = entity_types.normalize_entity_token
        spelled: dict[str, str] = {}
        for folder, definition in registry.by_folder.items():
            spelled.setdefault(token(folder), definition.id)
        return {
            "root": entity_types.ENTITIES_FOLDER,
            "ids": {key: definition.id for key, definition in {**registry.by_alias, **registry.by_id}.items()},
            "folders": {key: definition.id for key, definition in registry.by_folder.items()},
            "spelled": spelled,
            "filed": sorted({definition.folder for definition in registry.active_definitions}),
            "linked": sorted({vault.free_name_key(definition.folder) for definition in registry.active_definitions}),
            "families": {
                definition.id: registry.family_of(definition.id) or definition.id
                for definition in registry.active_definitions
            },
            "cues": entity_recurrence._cue_snapshot(registry),  # noqa: SLF001
            "fingerprint": registry.fingerprint,
        }

    return read_engine_audit_fields_state._steady(root, paths, build)  # noqa: SLF001
