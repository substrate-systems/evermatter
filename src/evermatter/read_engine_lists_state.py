"""The frame's ``state.lists``: the names, the limits and the sentences of the trash list and the held list.

A value here comes from the constant that Python's own answer uses. Where that code writes a sentence in place and has
no constant for it, the sentence is repeated here under a comment that names the code, and the two must change together
(``native/test_lists_parity.py`` compares the replies). The lists also read ``state.browse``, which holds the path rules;
``native/read-engine/src/lists`` names what it does with each value.
"""

from __future__ import annotations

from typing import Any


def _held() -> dict[str, Any]:
    """What `held_operation.listing` and `vault_store.held` answer by. `{count}`, `{reason}`, `{shown}` and `{total}`
    are the places that the engine fills."""
    from . import held_operation
    from .vault_store import held, projector, relationship_files

    # `held_operation.listing`: what follows the count of the items that wait for a choice.
    choose = (
        "a choice. The disk version may be an outside change or an earlier save. Compare both versions. "
        f"Where available, {held.KEEP_MINE} replaces the stored page with the disk version, "
        f"including a deletion. {held.KEEP_STORE} restores the stored version on disk."
    )
    return {
        "kind": held_operation.LIST_MODE,
        "default_limit": held_operation._DEFAULT_LIMIT,  # noqa: SLF001
        "max_limit": held_operation._MAX_LIMIT,  # noqa: SLF001
        # `held_operation.listing`, sentence by sentence.
        "nothing": "Nothing is held: no outside edit or delete waits for a choice.",
        "one_waits": f"{{count}} file needs {choose}",
        "many_wait": f"{{count}} files need {choose}",
        "one_blocked": "{count} held item cannot be resolved here. {reason}",
        "many_blocked": "{count} held items cannot be resolved here. {reason}",
        "part": "Showing {shown} of {total}.",
        "resolve_with": (
            "manage_memory operation maintenance.held_resolve with path, one of the item's choices, "
            "the item's item_version and why. "
            f"{held.KEEP_STORE} saves the person's file first, so no bytes are lost."
        ),
        # `HeldItem.choices`: where keep-mine can still work, and where it cannot.
        "choices": list(held.CHOICES),
        "store_only": [held.KEEP_STORE],
        "body_limit": projector.HELD_BODY_LIMIT,
        "too_large": held.LARGE_BLOCK,
        # A file with this mark may hold a block of relationships, which Python takes off before it hashes the file.
        "relations_mark": relationship_files._MARKER.decode("ascii"),  # noqa: SLF001
    }


def lists_frame_state() -> dict[str, Any]:
    """The frame's ``state.lists``, for the vault that the process is bound to."""
    from . import preserve, trash_metadata

    return {
        "trash": {
            "folder": trash_metadata.TRASH_SUBPATH,
            "note": trash_metadata.METADATA_SUFFIX,
            # `preserve._sidecar_name`: the end of the page beside a Markdown original, and beside any other.
            "beside_markdown": preserve.MARKDOWN_NOTES_SUFFIX,
            "beside": ".md",
        },
        "held": _held(),
    }
