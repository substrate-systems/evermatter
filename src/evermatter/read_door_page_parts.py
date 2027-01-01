"""What the engine must be told for the part of a page that does not follow from the page alone."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def frame(root: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    """The extra frame fields of `part: history`; no other read needs one."""
    if arguments.get("part") != "history":
        return {}
    from . import kbdir, page_log
    from .governance import egress
    from .vault_store import read

    # The engine reads the live log alone, from the store, and its empty revision envelope says nothing of a name looked
    # up. Once older entries stand in an archive, Python reads the history.
    return {"history": (
        read.serves(root, kbdir.managed_join("log.md")) and not egress.name_lookup_required(root)
        and not page_log.has_archives(root)
    )}
