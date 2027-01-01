"""State which header fields a save of a note may not set, as `src/note/fields.rs` reads it.

Each check of `set_frontmatter_field` that decides by the name of the field is stated as the names that it holds, and
the engine gives a call for one of them back. Of a field with the names that a page answers to, a call may be saved
once `claimed` says that no other page has one of them.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import (
    entity_candidates,
    kind_move,
    memory_refs,
    page_fields,
    page_lineage,
    relation_registry,
    sensitivity_classes,
    set_frontmatter_field,
    vault,
    working_set_index,
)

#: The keys of a verdict on a page (`governed_value`), of a page's title, and of a manifest's saved views (`kept_field`).
#: The page schema fixes them.
# nosemgrep: ep-word-set -- field names that the page schema fixes, no words of a person
_WORKED_OUT = frozenset({"outcome", "title", "views"})


def kept(root: Path) -> list[str]:
    """The fields that Python keeps to itself, folded, because Python folds some names before it looks."""
    names = {
        # no write may set these (`require_writable_field`)
        vault.UPDATED_FIELD, *page_lineage.FIELDS, *memory_refs.IDENTITY_KEYS, *vault.EXCLUDED_FRONTMATTER_FIELDS,
        # these change the page's kind, or hold names, topics or a verdict that Python works out
        *kind_move.KIND_FIELDS, *entity_candidates.alias_fields(), set_frontmatter_field.TOPICS_FIELD,
        sensitivity_classes.FIELD, *_WORKED_OUT,
        # Python checks these on an entity's page against its type, each other and the owner's day
        *page_fields.SHIPPED_LIFE_DATE_FIELDS, *page_fields.life_date_fields(root).values(),
        # these lead to other pages, or carry a project key, for which Python also writes the registry of the projects
        *page_fields.pointer_fields(root), *relation_registry.load_registry(root).frontmatter_fields(),
    }
    return sorted({name.strip().casefold() for name in names})


def name_fields() -> list[str]:
    """The fields that a save may set to the names of a page. Python judges each learned name, and its answer tells how."""
    return sorted({*entity_candidates.alias_fields()} - {working_set_index.LEARNED_ALIASES_FIELD})


def claimed(root: Path, call: Mapping[str, Any]) -> list[str] | None:
    """The pages that answer to one of the names that ``call`` gives to its page, as Python finds them before such a save
    (`entity_candidates.refuse_claimed_aliases`). None for a call that gives no names.

    Python looks the names up in an index of its own, which may be behind the store, so the engine cannot look for itself.
    """
    given = call.get("fields")
    values = [given[name] for name in name_fields() if name in given] if isinstance(given, Mapping) else []
    if not values:
        return None
    names = [name.strip() for value in values for name in entity_candidates._aliases(value) if name.strip()]
    return sorted({page for pages in entity_candidates.claimed_names(root, names).values() for page in pages})
