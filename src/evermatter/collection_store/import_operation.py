"""The tool operation that imports a store-mode vault's file collections into its collection store.

A module of its own, so that the CLI fence (``vault_store.cli_fence``) names the operation without loading the
store; ``served_import`` runs it.
"""

from __future__ import annotations

from pathlib import Path

OPERATION = "maintenance.collections"


def route(vault_root: Path) -> str:
    """How this vault's owner moves a collection that is kept in files into the collection store."""
    from ..vault_store import mode

    if mode.store_mode_active(vault_root):
        return (f"preview the move with `inspect_memory` and the operation `{OPERATION}`, then apply it with "
                "`manage_memory`, the same operation, the preview's plan_id and a why")
    return ("stop the service, run `evermatter collections migrate --vault <vault> --apply` on its host, and start "
            "the service again")
