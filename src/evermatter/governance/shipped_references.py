"""The references that the product itself writes in its contracts, examples and suggestions.

A restricted caller's answer marks each reference that no page the caller may see answers. An example path in a
collection contract, or a folder that a starter pack suggests, names no page either, but the caller needs it to make a
valid call. The set follows from the shipped text alone, never from the vault, so an answer that keeps these references
tells nothing about a page.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from .. import context_refs
from ..kbdir import managed_join


def shipped_references() -> frozenset[str]:
    """Each reference in the shipped texts, with every folder above it, spelled for the vault layout in use."""
    return _shipped_references(managed_join(""))


@lru_cache(maxsize=8)
def _shipped_references(root: str) -> frozenset[str]:
    # Imported here, not at module load: each of these modules reaches the release gate itself.
    from .. import adopt, knowledge_packs, layout, record_governance, record_memory

    texts = _strings((
        record_memory.parse_manifest_contract(),
        record_memory.parse_manifest_contract(store_vault=True),
        record_governance._first_planning_collection_route(),
        knowledge_packs.list_builtin_packs(),
        knowledge_packs.pack_schema(),
        adopt._safe_next_actions(True),
        # The samples in the note commands' contracts and in the authoring contract of `bootstrap`.
        layout.example_note_path("Research", "example-target"),
        layout.example_note_path("Research", "example.md"),
    ))
    path = re.compile(re.escape(root) + r"[^\s\"'`),;<>\[\]]+")
    found: set[str] = set()
    for text in texts:
        found.update(match.group() for match in context_refs.ARTIFACT_REFERENCE_TOKEN.finditer(text))
        for match in path.finditer(text):
            named = match.group().rstrip(".").rstrip("/")
            while named.startswith(root) and "/" in named:
                found.add(named)
                named = named.rpartition("/")[0]
    return frozenset(found)


@lru_cache(maxsize=1)
def shipped_file_names() -> frozenset[str]:
    """The names, in lower case, of the files that the product itself defines in every vault, such as `SKILL.md`.

    An error says such a name about the vault's layout, whether or not the caller may read a file that has it."""
    from .. import access, structured_collections

    starter = Path(access.__file__).parent / "_scaffold"
    return frozenset({
        structured_collections.MANIFEST_FILENAME, access.ACCESS_FILENAME,
        *(path.name.lower() for path in starter.rglob("*") if path.is_file()),
    })


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)
