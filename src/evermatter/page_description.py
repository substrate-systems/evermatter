"""The text a page's stored description is taken from: its prose without headings and contact lines.

`working_set_index.lede` skips a block that starts with a heading whole, and its result also feeds the
text that pages are matched by, so it stays as it is. A description is what a reader sees, so
`context_catalogue` prepares the prose here before it asks for the lede.

What counts as contact is registry data: the categories of the roles that declare the contact intent
(`context_roles`), under every spelling that the semantic-language registry resolves to them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import (
    context_intents,
    context_roles,
    semantic_blocks,
    semantic_language_registry,
    semantic_units,
)

#: Bump when `prose` reads a page differently, so that every stored description is built once more.
REVISION = 1

_LIST_ITEM = re.compile(r"(?:[-*+]|\d{1,9}[.)])\s")


def contact_labels(vault_root: Path) -> frozenset[str]:
    """Every category spelling that the vault's registries give to a role with the contact intent."""
    registry = semantic_language_registry.load_registry(vault_root)
    categories = context_roles.intent_categories(context_roles.load_roles(vault_root), context_intents.CONTACT)
    resolved = frozenset(
        found for raw in categories for result in (registry.resolve_category(raw),) for found in (result.key, result.resolved)
        if found
    )
    return frozenset(semantic_language_registry._category_labels(registry, resolved))  # noqa: SLF001 - the unit query's own alias rule


def basis(contact: frozenset[str]) -> str:
    """What stored descriptions depend on besides their pages. A catalogue that holds another value owes a full fold."""
    return json.dumps([REVISION, sorted(contact)], ensure_ascii=False)


def _is_contact_heading(title: str, contact: frozenset[str]) -> bool:
    try:
        key = semantic_units.heading_category(title)
    except ValueError:  # no letters or digits: it names no category
        return False
    return key in contact or semantic_language_registry.core_heading_category(title) in contact


def prose(body: str, contact: frozenset[str]) -> str:
    """`body` without its headings, the metadata rows under them, and the lines and sections of contact.

    A heading becomes a blank line, so the text on each side of it stays a paragraph of its own. A contact item goes
    with the lines that continue it, and a contact section with its subsections. Fenced text is never read as either.
    """
    kept: list[str] = []
    fence: tuple[str, int] | None = None
    section = 0  # the level of the contact section being left out, or 0
    under = 0  # the level of the heading whose metadata rows may still follow, or 0
    item: int | None = None  # the column where the text of the contact item being left out starts
    wraps = False  # whether the next line can continue that item without an indent
    for raw in body.splitlines():
        line = raw.expandtabs(4)
        text = line.strip()
        if fence is not None:
            if semantic_blocks._closes_fence(line, *fence):  # noqa: SLF001 - the parser's own fence rule
                fence = None
            if not section:
                kept.append(raw)
            continue
        indent = len(line) - len(line.lstrip())
        heading = semantic_blocks.heading(text) if indent < 4 else None
        opened = semantic_blocks.opened_fence(line)
        if item is not None and text:
            if indent >= item or (wraps and heading is None and opened is None and not _LIST_ITEM.match(text)):
                wraps = True
                continue
            item = None
        wraps = bool(text)
        if heading is not None:
            level, title = heading
            if not section or level <= section:
                section = level if _is_contact_heading(title, contact) else 0
            under = level
            kept.append("")
            continue
        fence = opened
        if section:
            continue
        if under and text:
            row = semantic_blocks.reserved_metadata_row(line)
            if row is not None:
                key, value = row
                if key == "category" and not contact.isdisjoint(semantic_units.category_keys(value)):
                    section = under
                continue
            under = 0
        if not contact.isdisjoint(semantic_units.compact_categories(text)):
            item = indent + 2
            continue
        kept.append(raw)
    return "\n".join(kept)
