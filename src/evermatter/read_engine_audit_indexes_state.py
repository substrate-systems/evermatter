"""The ``indexes`` part of ``state.audit`` in the read engine's frame: indexes, stored originals and receipts.

Each value comes from the constant, the registry or the switch that ``audit`` itself uses, so the two cannot drift
apart; ``native/read-engine/src/audit/`` names what it does with each. The state holds no result of a check.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

#: What ``indexes.rs`` answers.
CATEGORIES = frozenset({
    "index_drift",
    "embedding_drift",
    "graph_drift",
    "relevance_pairs_pending",
    "governance_receipts",
    "duplicated_sidecar",
    "semantic_recall_isolation",
    "skill_findings",
    "duplicate_content",
    "duplicate_source_url",
    "collection_view_corrections",
    "collection_import_gaps",
    "pack_part_held",
    "original_fixity",
})


def _counts(root: Path) -> dict[str, Any]:
    """The rows of the index page, and the folders whose pages they count."""
    from . import audit, entity_types, held_fs, homes, indexes, kbdir, note_types, vault

    owners = indexes._notes_owners(homes.load(root), root)  # noqa: SLF001
    only = indexes._compiled_areas_only(owners)  # noqa: SLF001
    return {
        "page": kbdir.managed_join("index.md"),
        "leaf": "index.md",
        "row": audit._COUNTS_ROW_PATTERN.pattern,  # noqa: SLF001
        "labels": ["sources", "notes", "entities"],
        "sources": kbdir.managed_join("Sources"),
        "notes": kbdir.managed_join("/".join(note_types.compiled_parent())).rstrip("/"),
        "entities": kbdir.managed_join("Entities"),
        "only": None if only is None else list(only),
        "owners": [[list(owner.parts), owner.token] for owner in owners],
        "types": {key: item.id for key, item in entity_types.load_entity_types(root).by_folder.items()},
        "skipped_prefixes": list(vault.VAULT_SCAN_SKIP_DIR_PREFIXES),
        "probe": held_fs.PROBE_ENTRY_RE.pattern,
        "whole": not kbdir.bound().unmanaged,
    }


def _fixity() -> dict[str, Any]:
    """The table of stored originals: how long its pass and its walk count, and what the owner does about each state."""
    from . import original_fixity

    return {
        "disabled": original_fixity.disabled(),
        "schema": json.dumps(original_fixity.SCHEMA_VERSION),
        "pass_seconds": 3 * original_fixity.pass_seconds(),
        "walk_seconds": 2 * original_fixity.walk_seconds(),
        "fixes": {state: original_fixity._fix(state) for state in original_fixity.REPORTED},  # noqa: SLF001
        "restored": original_fixity.RESTORED,
        "vault_copies": list(original_fixity._VAULT_COPIES),  # noqa: SLF001
    }


def _parts() -> dict[str, Any]:
    """The record of an installed domain pack, as ``domain_packs.record`` proves it."""
    from dataclasses import fields

    from .domain_packs import compare, record, switch
    from .domain_packs import format as pack_format

    return {
        "folder": record.directory(),
        "record_version": record.RECORD_VERSION,
        "page": record.PAGE_SIZE,
        "states": list(record.STATES),
        "unfinished": [record.INSTALLING, record.UPGRADING],
        "fields": sorted(field.name for field in fields(record.PackRecord)),
        "actions": sorted(record.UPGRADE_PART_ACTIONS),
        "create": record.CREATE,
        "skill": pack_format.KIND_SKILL,
        "collection": pack_format.KIND_COLLECTION,
        "created": record.CREATED,
        "mapped": record.MAPPED,
        "blocking": switch.BLOCKING,
        "refused": compare.REVISE_REFUSED,
        "deleted": compare.DELETED,
    }


def _queues(root: Path) -> dict[str, Any]:
    """What the collections' store holds for the owner. A store whose ownership cannot be proved sends none."""
    from .collection_store import capability, ownership, served_import

    try:
        owned = ownership.current(root)
        admitted = {"marked": owned.marker is not None, "collections": sorted(owned.admitted)}
    except Exception:  # noqa: BLE001 - Python's own check answers "unknown" for each of them
        admitted = None
    before, after = served_import.message({"paths": []}, named=False).split("0", 1)
    return {
        "admitted": admitted,
        "summaries": capability.records_summary_enabled(root),
        "gap": served_import.GAP,
        "acknowledged": served_import.GAP_ACK,
        "told": [before, after],
        "operation": served_import.OPERATION,
    }


def _receipts(root: Path) -> dict[str, Any]:
    """Where the chains of the governance receipts stand, and what a receipt may hold."""
    from . import index_paths, kbdir, memory_refs
    from .governance import receipts

    events = receipts._events_root(root)  # noqa: SLF001
    names = f"{receipts.GOVERNANCE_DIRNAME}/events"
    fields: dict[str, dict[str, list[str]]] = {}
    for (kind, phase), known in receipts._EVENT_PAYLOAD_FIELDS.items():  # noqa: SLF001
        fields.setdefault(kind, {})[phase] = sorted(known)
    return {
        "sidecar": str(index_paths.governance_sidecar_path(root)),
        # Behind a link the reply names some paths as they were called and others as they are.
        "events": str(events) if events == events.resolve() else None,
        "folders": [kbdir.managed_join(names)] + [
            kbdir.managed_join(names, layout=layout) for layout in kbdir.Layout if layout is not kbdir.bound().layout],
        "schema": receipts.SCHEMA,
        "fields": fields,
        "outcome": sorted(receipts._OUTCOME_FIELDS),  # noqa: SLF001
        "most_bytes": receipts.MAX_RECORD_BYTES,
        "most_outcomes": receipts.MAX_OUTCOMES,
        "references": list(memory_refs.REF_PREFIXES),
    }


def _drift(root: Path) -> dict[str, Any]:
    """What the vectors and the graph cover."""
    from . import epistemic_graph, index_paths

    return {
        "sidecar": str(index_paths.sidecar_path(root)),
        "managed_only": index_paths.index_scope() == "kb",
        "skipped": sorted(index_paths.SKIP_MARKDOWN_NAMES),
        "graph": epistemic_graph.graph_enabled(),
    }


def _copies() -> dict[str, Any]:
    """The headings of a media sidecar, and the lines that each render of it writes again."""
    from . import kbdir, sidecar_repair

    return {
        "folder": kbdir.managed_join("Evidence/"),
        "preserved": sidecar_repair.PRESERVED_HEADING,
        "extracted": sidecar_repair.EXTRACTED_HEADING,
        "sentinel": sidecar_repair.PRESERVED_NOTES_SENTINEL,
        "rendered": sidecar_repair._BOILERPLATE_RE.pattern,  # noqa: SLF001
    }


def _pairs() -> dict[str, Any]:
    """Where the usage logs stand, and which of their questions the golden set has."""
    import inspect

    from . import audit

    disabled = bool(os.environ.get("EVERMATTER_DISABLE_RELEVANCE_CHECK"))
    golden = None
    if not disabled:
        try:
            golden = sorted(audit._relevance_golden_queries(audit._RELEVANCE_GOLDEN))  # noqa: SLF001
        except Exception:  # noqa: BLE001 - Python's own check raises it again
            golden = None
    window = inspect.signature(audit._check_relevance_pairs_pending).parameters["window_seconds"]  # noqa: SLF001
    return {
        "disabled": disabled,
        "logs": str(audit._RELEVANCE_LOGS_DIR),  # noqa: SLF001
        "golden": golden,
        "window_seconds": window.default,
        "tools": ["note", "replace"],
    }


def _duplicates(root: Path) -> dict[str, Any]:
    """What the duplicate checks judge a page by. The lookup of an address judges a Source by the same."""
    from . import audit, duplicates
    from .read_engine_address_state import address_frame_state

    address = address_frame_state(root)
    names = set(audit.DUPLICATE_CATEGORIES)
    return {
        "address": address,
        "evidence": duplicates.EVIDENCE,
        "capture_heading": address["capture_heading"],
        "retired": address["retired"],
        "protected_prefix": address["protected_prefix"],
        # `audit.audit` walks this intersection. Its order is one of this process, so it cannot be known elsewhere.
        "order": list(set(names) & set(audit.DUPLICATE_CATEGORIES)),
    }


def _skills(root: Path) -> dict[str, Any]:
    """The limits of a skill, and where a credential can begin (`scrubber`)."""
    from . import (
        claude_skill_limits,
        context_catalogue,
        reserved_paths,
        skill_files,
        skill_findings,
        vault_skills,
    )
    from .governance import scrubber

    limits = claude_skill_limits.load()
    return {
        "sidecar": str(context_catalogue.sidecar_path(root)),
        "schema": context_catalogue.SCHEMA_VERSION,
        "built": context_catalogue._built_basis(),  # noqa: SLF001
        "live": "live",
        "per_kind": skill_findings.PER_KIND,
        "shown": skill_findings._SHOWN,  # noqa: SLF001
        "target_chars": skill_findings._TARGET_CHARS,  # noqa: SLF001
        "name_chars": vault_skills.NAME_MAX_CHARS,
        "description_chars": vault_skills.DESCRIPTION_MAX_CHARS,
        "files": {
            "listed": skill_files.SERVED_MAX_FILES - 1,
            "scanned": skill_files.SCAN_MAX,
            "sniffed": skill_files.SNIFF_BYTES,
            "relations": reserved_paths.RELATIONS_FILE_SUFFIX,
        },
        "served_files": skill_files.SERVED_MAX_FILES,
        "served_bytes": skill_files.SERVED_MAX_BYTES,
        "limits": {
            "skills_per_server": limits.skills_per_server,
            "text_file_bytes": limits.text_file_bytes,
            "skill_bytes": limits.skill_bytes,
            "unscanned_suffixes": sorted(limits.unscanned_suffixes),
            "lock_file_estimate": limits.lock_file_estimate,
            "dependency_lock_files": sorted(limits.dependency_lock_files),
            "blocked_text_folders": sorted(limits.blocked_text_folders),
            "core_body_lines": limits.core_body_lines,
        },
        "scrubber": {
            "anchors": list(scrubber._ANCHORS),  # noqa: SLF001
            "shortest": scrubber._ENTROPY_MIN_LEN,  # noqa: SLF001
        },
    }


def _isolation(root: Path) -> dict[str, Any]:
    """The derived files that the census of derived rows reads beside the store."""
    from . import audit, claims, deferred_index, index_paths, state_paths

    return {
        "limit": audit._SEMANTIC_ISOLATION_CENSUS_LIMIT,  # noqa: SLF001
        "folder": str(state_paths.vault_state_dir(root)),
        "vectors": index_paths.sidecar_path(root).name,
        "claims": claims.sidecar_path(root).name,
        "deferred": deferred_index.store_path(root).name,
        "images": index_paths.clip_sidecar_path(root).name,
    }


def indexes_state(root: Path) -> dict[str, Any]:
    """The part of the checks in ``audit/indexes.rs``. ``files`` names what the frame grants with the store's own."""
    from . import context_catalogue, index_paths, original_fixity

    return {
        "files": {
            "fixity": f"{original_fixity.STORE_DIRNAME}/{original_fixity.TABLE_NAME}",
            "governance": index_paths.governance_sidecar_path(root).name,
            "embeddings": index_paths.sidecar_path(root).name,
            "catalogue": context_catalogue.sidecar_path(root).name,
        },
        "counts": _counts(root),
        "fixity": _fixity(),
        "parts": _parts(),
        "queues": _queues(root),
        "receipts": _receipts(root),
        "drift": _drift(root),
        "copies": _copies(),
        "pairs": _pairs(),
        "duplicates": _duplicates(root),
        "skills": _skills(root),
        "isolation": _isolation(root),
    }
