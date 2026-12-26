"""What the read engine needs beside the store to answer which Sources hold one web address or one file.

The engine holds no word list, document form or setting of its own. Each value here comes from the function or the
constant that `sources_by_url.lookup` itself uses, so the two cannot drift. Only `_retired` asks for a class of status
where `duplicates.derive_page_payload` names one status: a second status of that class needs a change there.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import (
    document_forms,
    duplicates,
    held_fs,
    lexstore,
    link_providers,
    originals,
    reserved_paths,
    source_coverage,
    sources_by_url,
    upload_sessions,
)
from .governance import raw_protection
from .vocabulary import registry


def _retired() -> list[str]:
    """The statuses of a page that holds no payload any more (`duplicates.derive_page_payload`)."""
    return [
        entry.key for entry in registry.pack_entries("statuses.yaml") if entry.attributes.get("class") == "superseded"
    ]


def _full_texts() -> list[str]:
    """Every spelling of a document form that holds the work's text, as `document_forms.holds_work_text` answers it."""
    spellings = (
        spelling for entry in registry.pack_entries(document_forms.PACK) for spelling in (entry.key, *entry.aliases)
    )
    return [spelling for spelling in spellings if document_forms.holds_work_text(spelling)]


def _indexed(root: Path) -> bool:
    """Whether the duplicate index of a store-mode vault can answer. A vault of files is never asked: the question
    can start a repair of its catalogue, and the engine serves no such vault."""
    return lexstore.store_rows_serve(root) and lexstore._duplicate_index_store(root) is not None  # noqa: SLF001


def _store_binding(root: Path) -> bool:
    """Whether the vault's media store can be read. `duplicates.original_recorded` counts no original while it cannot."""
    try:
        originals.binding_for(root)
    except (OSError, ValueError, held_fs.HeldFsError, reserved_paths.ReservedPathLeafError):
        return False
    return True


def address_frame_state(vault_root: str | os.PathLike[str]) -> dict[str, Any]:
    """The frame's ``state.address``."""
    root = Path(vault_root)
    return {
        "indexed": _indexed(root),
        "catalogue_schema": str(lexstore.SCHEMA_VERSION),
        "sources": duplicates.SOURCES,
        "protected_prefix": raw_protection.PREFIX,
        "relations_suffix": reserved_paths.RELATIONS_FILE_SUFFIX,
        "capture_heading": source_coverage.CAPTURE_HEADING,
        "retired": _retired(),
        "full_texts": _full_texts(),
        "store_binding": _store_binding(root),
        "limit": sources_by_url.LIMIT,
        "item_hosts": [host for row in link_providers.rows() for host in row.hosts],
        "max_upload_bytes": upload_sessions.max_bytes_from_env(),
        # A text, because the engine's maps sort their keys and the reply keeps Python's order.
        "discussion": json.dumps(sources_by_url.discussion_settings(), ensure_ascii=False, separators=(",", ":")),
    }
