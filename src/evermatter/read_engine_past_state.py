"""The frame's ``state.past``: what the engine reads the history of a row by, beside the store.

Each value comes from the function or the constant that `collection_store.history.row_history` and its facade use, so the
two cannot drift apart. ``native/read-engine/src/past/row.rs`` names what it does with each. The frame carries
``state.read`` (`read_engine_client.read_frame_state`) beside it, by which the engine asks again whether governance decides
anything for this vault.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def state(
    vault_root: str | os.PathLike[str], args: Mapping[str, Any], *, profile: str, pending_saves: int,
) -> dict[str, Any]:
    """``state.past`` for one call of the leaf of ``profile`` with ``args``, the same that the frame carries.

    ``pending_saves`` counts the saves of the caller's login that were still queued when the caller stopped waiting, as in
    `read_engine_client.records_frame_state`.
    """
    from . import (
        collection_profiles,
        collection_refs,
        kbdir,
        memory_refs,
        mutation_terminal,
        record_history,
    )
    from .collection_store import ownership, row_binding, types
    from .governance import lifecycle, raw_protection
    from .planning_values import PlanningValues
    from .read_engine_client import _released_whole
    from .vault_store import mode

    root = Path(vault_root)
    planned = profile == collection_profiles.PLANNING_PROFILE.name
    owned = ownership.current(root)
    declared = types.builtin_types()[profile]
    return {
        "profile": profile,
        "type_version": declared.version,
        "references": sorted({reference.field for name in declared.validators
                              for reference in types.named_validator(name).references()}),
        "by_plan": planned,
        # The one field whose saved views are checked against the vault's registry when a manifest is read.
        "registered": {"horizon": list(PlanningValues(root).values("horizon"))} if planned else {},
        "pending_saves": pending_saves,
        "store_mode": mode.store_mode_active(root),
        "admitted": sorted(owned.admitted),
        "released": _released_whole(root),
        "forgotten": bool(lifecycle.tombstoned_paths(root)),
        "file_titles": _file_titles(root, owned, profile)
        if collection_refs.names_a_title(args.get("collection")) else None,
        "ref_prefix": memory_refs.REF_PREFIX,
        "history_root": record_history.history_root(),
        "page_default": record_history.PAGE_DEFAULT,
        "page_max": record_history.PAGE_MAX,
        "head_rows": row_binding.ROW_HEAD_MAX_ROWS,
        "control_operations": sorted(mutation_terminal.CONTROL_OPERATIONS),
        "raw_prefix": raw_protection.PREFIX.casefold(),
        "former": kbdir.bound().former,
    }


def _file_titles(root: Path, owned: Any, profile: str) -> list[str]:
    """The keys of the titles of the profile's collections that are files, which the store does not list."""
    from . import record_governance, vault
    from . import structured_collections as collections
    from .governance import artifact_census

    unreadable: list = []
    with record_governance.authorization_pass(root):
        files = collections.discover_file_manifests(
            root, owned, lambda path: record_governance._authorize(root, path),  # noqa: SLF001
            unreadable, listing=artifact_census.vault_listing(root))
    return sorted(vault.title_key(manifest.title) for manifest in files if manifest.semantic_profile == profile)
