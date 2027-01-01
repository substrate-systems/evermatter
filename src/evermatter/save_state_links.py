"""What a door states of the vault for the links and the marks of a row, as `src/record/links.rs` reads it.

A link is resolved over the names of all pages, which the engine reads from the store. It gets here what the store does
not say: how the vault is laid out, which files a link may name beside the stored pages, the registry of sensitivity
classes, and what the policy says of a class. Whether all of it still holds is told by the trail of the state's part
``record`` and by the digest of the policy.
"""

from __future__ import annotations

from pathlib import Path

from . import kbdir, planning, save_state_notes, save_state_rows, sensitivity_classes
from .collection_store import link_values
from .governance import lifecycle, policy
from .vault_store import read


def loose(vault_root: Path, titles: save_state_notes.Titles | None = None) -> dict[str, str]:
    """The files that a link may name and that have no row, each with its title. To find them takes a walk of the vault.

    ``titles`` are those that the caller kept from its last save (`save_state_notes.loose`)."""
    with read.snapshot(vault_root) as view:
        found = save_state_notes.loose(vault_root, view.connection, titles)
    return {path: title or "" for path, (title, _holds) in found.items()}


def state(vault_root: Path, files: dict[str, str] | None) -> dict[str, object]:
    """``files`` are the `loose` ones. None says that nobody looked for them: the core then resolves no title and no path,
    and asks for them instead."""
    active, held = sensitivity_classes.active_keys(vault_root), sensitivity_classes.held_keys(vault_root)
    return {
        "layout": save_state_rows._layout(vault_root),  # noqa: SLF001
        "log": kbdir.managed_join("log.md"),
        "loose": files,
        "has_tombstones": bool(lifecycle.tombstoned_paths(vault_root)),
        "most_notes": link_values._WARNED,  # noqa: SLF001
        "most_candidates": link_values._CANDIDATES,  # noqa: SLF001
        "classes": list(active),
        "kept_classes": [key for key in held if key not in active],
        "disclosure": _disclosure(vault_root),
        "roles": list(planning.EVIDENCE_ROLES),
    }


def _disclosure(vault_root: Path) -> list[tuple[str, object]] | None:
    """What `writer._with_sensitivity` says of the policy, for the caller of this request.

    None under a policy that names classes: then each row has an answer of its own, and Python gives it.
    """
    compiled = policy.load(vault_root)
    if compiled.blocked or compiled.class_scope_ids:
        return None
    return list(sensitivity_classes.disclosure(vault_root, None, declared=()).items())
