"""Take older paths with the words out of the lineage that a page or a kept version records."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .. import page_lineage
from ..record_formats import splice_markdown_frontmatter
from .wordings import Wordings


def without_wordings(text: str, wordings: Wordings) -> str:
    front, has_block = page_lineage.read_front(text)
    if not has_block:
        return text
    changes: dict[str, Any] = {}
    emptied: list[str] = []
    for key in sorted(page_lineage.FIELDS):
        recorded = front.get(key)
        if not isinstance(recorded, list):
            continue
        kept = [entry for entry in recorded if not _held(entry, wordings)]
        if len(kept) == len(recorded):
            continue
        if kept:
            changes[key] = kept
        else:
            emptied.append(key)
    if not changes and not emptied:
        return text
    return splice_markdown_frontmatter(text, changes, delete_fields=tuple(emptied))


def _held(entry: object, wordings: Wordings) -> bool:
    if isinstance(entry, Mapping):
        return any(_held(value, wordings) for value in entry.values())
    if isinstance(entry, list):
        return any(_held(value, wordings) for value in entry)
    return isinstance(entry, str) and wordings.stand_in_name(entry)
