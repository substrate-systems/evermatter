"""The ``links`` part of ``state.audit`` in the read engine's frame: an audit of links, citations and lineage.

The checks stand in ``native/read-engine/src/audit/links.rs``. Each value comes from the registry, constant or function
that Python's own check uses, so the two cannot drift apart. A repair that names a public call is sent as finished text
with the places of a page's own values marked, for only the worker knows which surface the caller has.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

#: What ``links.rs`` answers.
CATEGORIES = frozenset({
    "broken_wikilink", "forward_reference", "orphan_entity", "unresolved_source_citation", "reference_identity",
    "owner_identity", "source_pointer_drift", "source_identity_conflict", "source_correction_unanswered",
    "supersession_integrity", "relationship_orphan", "missing_sources", "derivation_double_counting",
})


def links_state(vault_root: Path) -> dict[str, Any]:
    """What the checks of links, citations and lineage go by."""
    from . import (
        epistemic_graph,
        memory_refs,
        note_types,
        preserve,
        relation_registry,
        source_closure,
        source_corrections,
        source_custody,
    )
    from .governance import raw_protection

    basis = note_types.Basis(vault_root)
    return {
        "types": {
            "compiled": basis.keys(note_types.compiled),
            "raw": basis.keys(note_types.raw),
            "captured": basis.keys(note_types.captured_source),
            "sources_required": basis.keys(note_types.sources_required),
        },
        "entities": "Entities/",
        "graph": epistemic_graph.graph_enabled(),
        "mention": relation_registry.NAME_MENTION_ORIGIN,
        "captured": ["Sources/", "Evidence/"],
        "ref_prefixes": list(memory_refs.REF_PREFIXES),
        "receipt_bytes": source_corrections.RECEIPT_MAX_BYTES,
        "hops": source_corrections.MAX_HOPS,
        "custody": source_custody.manifest_root(vault_root).name,
        "protected": raw_protection.PREFIX,
        "notes_suffix": preserve.MARKDOWN_NOTES_SUFFIX,
        "ref_written": memory_refs.REF_PREFIX,
        "id_field": memory_refs.ID_FIELD,
        **_identity_steps(),
        **_pointers(vault_root),
        **_lineage(vault_root),
        "owner": _owner(vault_root),
        "listed_claims": source_closure.PUBLIC_UNRESOLVED_LIMIT,
        "claim_bytes": source_closure.PUBLIC_SOURCE_VALUE_BYTES,
    }


def _template(text: str, **written: str) -> str | None:
    """A finished text with each value of a page, as the text has it, turned into its name between two NUL characters.

    None when the surface writes one of them in another way, so the engine leaves that text to Python."""
    for name, value in written.items():
        if text.count(value) != 1:
            return None
        text = text.replace(value, f"\0{name}\0")
    return text


def _identity_steps() -> dict[str, Any]:
    from . import document_identity as identity

    shown = {"state": identity.CONFLICT, "declared_dois": ["<doi>"]}
    named = identity.correction_call("<ref>", None, shown).replace("<doi>", "\0doi\0")
    return {"conflict": identity.CONFLICT, "one_doi": _template(named, ref="<ref>"),
            "other_dois": _template(identity.correction_call("<ref>", None, {}), ref="<ref>")}


def _pointers(vault_root: Path) -> dict[str, Any]:
    from . import capabilities, originals, source_pointers, source_taxonomy

    def call(arguments: dict[str, str], **written: str) -> str | None:
        return _template(capabilities.active_call_text("manage_memory_file", arguments), **written)

    # `audit._source_pointer_fix` with each path in its place.
    repoint = {"operation": "reclassify", "path": "<card>", "artifact_path": "<candidate>",
               "reason": "<why the pointer changes>"}
    calls = {
        "move_back": call({"operation": "move", "old_path": "<candidate>", "new_path": "<recorded>"},
                          candidate="'<candidate>'", recorded="'<recorded>'"),
        "repoint": call(repoint, card="'<card>'", candidate="'<candidate>'"),
        "repoint_unknown": call({**repoint, "artifact_path": "<where the card's bytes are now>"}, card="'<card>'"),
    }
    return {
        "offloaded": originals.binding_for(vault_root) is not None,
        "pointers": list(originals.SCALAR_POINTERS),
        "descriptors": list(originals.NESTED_POINTERS),
        "descriptor_path": originals.NESTED_PATH_KEY,
        "sized_descriptor": originals.GOVERNANCE_COMPANION,
        "sources": f"{source_taxonomy.SOURCES_ROOT}/",
        "problems": source_pointers.PROBLEM_TEXT,
        "pointer_calls": calls if all(calls.values()) else None,
    }


def _owner(vault_root: Path) -> dict[str, Any] | None:
    """What ``audit._check_owner_identity`` goes by, None where it can only say ``unknown``."""
    from . import context_catalogue, owner_identity, read_engine_recall_day

    rules = read_engine_recall_day._owner_page(vault_root)  # noqa: SLF001
    if not rules["marked"]:
        return None
    allowed = ", ".join(owner_identity.types_that_carry_the_mark(vault_root))
    stray = owner_identity.mark_call(vault_root, "<path of one page above>", False)
    live = owner_identity.mark_call(vault_root, "<path of a page the owner says is not theirs>", False)
    return {
        "file": context_catalogue.SIDECAR_NAME,
        "schema": str(context_catalogue.SCHEMA_VERSION),
        "built": context_catalogue._built_basis(),  # noqa: SLF001
        "types": rules["types"],
        "live": rules["live"],
        "stray_fix": f"For each page above, clear the mark with `{stray}`; or, when the owner says it is their page, "
                     f"give it an entity type that can carry the mark (one of: {allowed})",
        "live_fix": f"Ask the owner which of \0paths\0 is theirs, then clear the mark on each page they say is not "
                    f"theirs with `{live}`",
    }


def _lineage(vault_root: Path) -> dict[str, Any]:
    """What the checks of versions, sources and stored relationships go by."""
    from . import (
        access,
        audit,
        context_refs,
        lexstore,
        lifecycle_statuses,
        memory_refs,
        structure_promotion,
    )
    from .governance import page_admission
    from .vault_store import rederive
    from .vocabulary import registry

    _fingerprint, tiers, closed = access.unbounded_policy_state(vault_root)
    entries = registry.load(lifecycle_statuses.SPEC, None).entries
    depth, edges = audit._derivation_traversal_limits()  # noqa: SLF001
    return {
        "writable": not closed and not tiers["readonly"],
        "statuses": sorted(entries),
        "live": sorted(key for key in entries if lifecycle_statuses.Classification(lifecycle_statuses.canonical_class(key)).live),
        "broad_endings": list(structure_promotion.BREADTH_SLUG_SUFFIXES),
        "broad_tags": sorted(structure_promotion.BREADTH_TAGS),
        "deepest": depth,
        "most_edges": edges,
        "stored_scheme": context_refs.STORED_SCHEME,
        "ref_stored": context_refs.stored(memory_refs.REF_PREFIX),
        "rows": {
            "overlay_revision_key": rederive.OVERLAY_REVISION,
            "registry_revision_key": rederive.REGISTRY_REVISION,
            "owner_schema_key": rederive.OWNER_SCHEMA,
            "owner_schema": rederive.OWNER_SCHEMA_VERSION,
            "admission_key": rederive.ADMISSION_VERSION,
            "admission": page_admission.FACTS_VERSION,
            "catalogue_schema": str(lexstore.SCHEMA_VERSION),
        },
    }
