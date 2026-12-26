"""What the read engine needs beside the files of packs to list them, to show held parts and to read a kept pack.

The engine holds no folder name, registry or vocabulary limit of its own. Each value here comes from the function or the
constant that `domain_packs` itself reads, so the two cannot drift.
"""

from __future__ import annotations

from dataclasses import fields
from typing import Any

from . import (
    context_refs,
    find_corpus,
    kbdir,
    knowledge_packs,
    reserved_paths,
    structured_collections,
    vault,
    vault_skills,
    vocabulary,
)
from .domain_packs import HOLD_REVIEW_CATEGORY, HOLD_REVIEW_NAMESPACE, operations, record
from .domain_packs import format as pack_format


def _closed_heads() -> list[str]:
    """The first folders of a path, case-folded, below which `format._managed_path` takes no part, and some more.

    A head of the reserved families closes its whole folder, where Python may close one file in it. So the engine leaves
    a part there to Python and never takes one that Python refuses.
    """
    managed, unmanaged = kbdir.managed_state()
    reserved = (
        path.partition("/")[0]
        for family in reserved_paths.internal_state_registry() for path in (*family.exact, *family.trees)
    )
    return sorted({name.casefold() for name in (
        *vault.APPEND_ONLY_KB_SUBPATHS, knowledge_packs.PACK_SELECTION_DIR,
        kbdir.managed_root_key(layout=kbdir.Layout.NESTED), managed, *unmanaged, *reserved,
    ) if name})


def _format() -> dict[str, Any]:
    """What `format.parse` asks of the registries, of the vault's own names and of a collection's limits."""
    return {
        "registries": {name: spec.cap for name, spec in vocabulary.registry_specs().items()},
        "system_keys": sorted(pack_format.SYSTEM_KEYS),
        "row_keys": sorted({*pack_format.ROW_KEYS, pack_format.STORAGE_KEY}),
        "max_fields": structured_collections.MAX_SCHEMA_FIELDS,
        "manifest": structured_collections.MANIFEST_FILENAME,
        "skill": vault_skills.SKILL_FILE,
        "closed_heads": _closed_heads(),
        "closed_names": sorted(name.casefold() for name in find_corpus.EXCLUDED_DIR_NAMES),
    }


def packs_frame_state() -> dict[str, Any]:
    """The frame's ``state.packs``, for the vault whose managed root is bound."""
    return {
        "operation": operations.OPERATION,
        "records": record.directory(),
        "sources": record.source_rel("", "").rpartition("/")[0],
        "record_fields": [item.name for item in fields(record.PackRecord)],
        "category": HOLD_REVIEW_CATEGORY,
        "reference": f"{context_refs.SCHEME}://{HOLD_REVIEW_NAMESPACE}",
        "format": _format(),
    }
