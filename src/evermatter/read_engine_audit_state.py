"""The ``state.audit`` part of the read engine's frame: what an audit reads of the worker.

``common`` is what every audit reads: the worker's day, which pages the corpus takes, and how the report presents its
findings. Each group of checks in ``native/read-engine/src/audit/`` has a part and a module of its own here, and a frame
carries the parts of the groups that its call names. Each value comes from the registry, constant or function that
Python's own check uses. An audit also reads ``state.read``.
"""

from __future__ import annotations

import datetime
from collections.abc import Collection
from pathlib import Path
from typing import Any


def audit_frame_state(vault_root: Path | str, categories: Collection[Any] | None = None) -> dict[str, Any]:
    """The frame's ``state.audit`` for the categories of a call, or for every group without them.

    A save changes the registries and a switch of the process can change, so a caller builds it for each request.
    """
    from . import read_engine_audit_dates_state as dates
    from . import read_engine_audit_indexes_state as indexes

    root = Path(vault_root)
    state = {"common": common_state()}
    named = None if categories is None else {name for name in categories if isinstance(name, str)}
    if named is None or named & dates.CATEGORIES:
        state["dates"] = dates.dates_state(root, named)
    if named is None or named & indexes.CATEGORIES:
        state["indexes"] = indexes.indexes_state(root)
    return state


def common_state() -> dict[str, Any]:
    """What an audit reads whatever its categories, for the vault that the process is bound to."""
    from . import (
        audit,
        document_containers,
        extraction_parts,
        kbdir,
        read_engine_client,
        request_budget,
    )
    from .read_engine_review_state import _walk

    return {
        "today": datetime.date.today().isoformat(),
        "walk": _walk(),
        "corpus": {
            "part_prefix": extraction_parts._PART_PREFIX,  # noqa: SLF001
            "withheld": list(read_engine_client.UNPORTED_HEADER_KEYS),
            "payload": document_containers._PAYLOAD_FOLDER_SUFFIX,  # noqa: SLF001
            "former": kbdir.bound().former,
        },
        "budgeted": request_budget.current() is not None,
        "samples": audit.DEFAULT_LEGACY_SAMPLE_LIMIT,
        "most_samples": audit.MAX_LEGACY_SAMPLE_LIMIT,
        "backlog": audit._LEGACY_BACKLOG_CODE,  # noqa: SLF001
        # `_actionable_finding_sort_key`: the last one stands behind the others.
        "leading": ["semantic_malformed_unit", "semantic_category_governance", "relation_registry"],
    }
