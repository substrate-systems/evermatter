"""What the read engine needs beside the files of packs to list them, to show held parts and to read a kept pack.

The engine holds no folder name, registry or vocabulary limit of its own. Each value here comes from the function or the
constant that `domain_packs` itself reads, so the two cannot drift.
"""

from __future__ import annotations

from dataclasses import fields
from typing import Any

from . import context_refs
from .domain_packs import HOLD_REVIEW_CATEGORY, HOLD_REVIEW_NAMESPACE, operations, record


def packs_frame_state() -> dict[str, Any]:
    """The frame's ``state.packs``, for the vault whose managed root is bound."""
    return {
        "operation": operations.OPERATION,
        "records": record.directory(),
        "record_fields": [item.name for item in fields(record.PackRecord)],
        "category": HOLD_REVIEW_CATEGORY,
        "reference": f"{context_refs.SCHEME}://{HOLD_REVIEW_NAMESPACE}",
    }
