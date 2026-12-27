"""State which header fields a save of a note may not set, as `src/note/fields.rs` reads it.

Each check of `set_frontmatter_field` that decides by the name of the field is stated as the names that it holds, and
the engine gives a call for one of them back.
"""

from __future__ import annotations

from pathlib import Path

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
