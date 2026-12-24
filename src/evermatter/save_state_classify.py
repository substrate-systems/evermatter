"""State what a classification of a page takes from the vault, as `src/note/classify.rs` reads it.

The engine compares the classes that a caller names with the registry's and with those that the page has, and gives the
answer about them that Python words. It gives every call back in a vault with a policy, for which no class is stated.
"""

from __future__ import annotations

from pathlib import Path

from . import access, page_fields, page_lineage, save_state_classes, sensitivity_classes, vault


def state(vault_root: Path) -> dict[str, object]:
    """The classes of the registry, and the pointer fields that this operation alone may write on a captured page."""
    return {
        "classes": save_state_classes.state(vault_root),
        "tiers": [access.TIER_READ_WRITE, access.TIER_APPEND_ONLY],
        "pointers": _pointers(vault_root),
        "lineage": page_lineage.LINEAGE_FIELD,
    }


def marks(vault_root: Path) -> tuple[object, ...]:
    """What `state` is read from beside the policy and the vocabularies that every save of a note is planned by."""
    return (
        *_pointers(vault_root), "", *sensitivity_classes.active_keys(vault_root), "",
        *sensitivity_classes.held_keys(vault_root),
    )


def _pointers(vault_root: Path) -> list[str]:
    """None at all where a tree is another tool's to edit: Python judges each path there."""
    if vault.CURATED_TREES:
        return []
    fields = page_fields.pointer_fields(vault_root)
    return sorted(field for field, writer in page_fields.writers(vault_root).items()
                  if writer == page_fields.WRITER_CLASSIFY and field in fields)
