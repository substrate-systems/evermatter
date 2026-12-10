"""The one pack list: guidance packs and installed domain packs, read from the selection file and the record.

Setup, the TUI and bootstrap show this list. Every function here only reads, so no call changes a pack, the selection
file or the record of installed packs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import knowledge_packs
from . import record as record_mod
from .errors import PackError

# The two kinds a pack list entry has: a closed set that this module defines.
GUIDANCE, DOMAIN = "guidance", "domain"
# A guidance pack is selected or only offered by the product; a domain pack shows the state its record holds.
SELECTED, AVAILABLE = "selected", "available"


def domain_packs(root: Path | str) -> tuple[list[dict[str, Any]], list[str]]:
    """Each installed domain pack as the record holds it, and a warning when the record does not read.

    A record that does not read gives no packs and a warning, never an empty list that looks like "none installed".
    """
    try:
        held = record_mod.read(Path(root))
    except PackError as error:
        return [], [f"{error.reason} {error.fix}"]
    entries = [
        {
            "kind": DOMAIN,
            "id": pack.id,
            "version": pack.version,
            "state": pack.state,
            "held_parts": sum(1 for part in pack.parts.values() if part.held),
            "capabilities": [
                {key: item[key] for key in ("id", "optional", "without_it") if key in item} for item in pack.capabilities
            ],
        }
        for pack in held.packs.values()
    ]
    return sorted(entries, key=lambda entry: entry["id"]), []


def one_list(root: Path | str, *, selection: dict | None = None, selected_only: bool = False) -> dict[str, Any]:
    """Every pack with its kind and state: the guidance packs of the catalogue, then the installed domain packs.

    A caller that already read the selection passes it as ``selection``. ``selected_only`` keeps only the guidance
    packs that the selection names, for a caller whose size is bounded.
    """
    selection = selection if selection is not None else knowledge_packs.selected_pack_state(root)
    chosen = set(selection["selected_pack_ids"])
    guidance = [
        {"kind": GUIDANCE, "id": pack["id"], "name": pack["name"], "state": SELECTED if pack["id"] in chosen else AVAILABLE}
        for pack in knowledge_packs.list_builtin_packs()
    ]
    if selected_only:
        guidance = [entry for entry in guidance if entry["state"] == SELECTED]
    domain, warnings = domain_packs(root)
    return {"packs": [*guidance, *domain], "warnings": [*selection["warnings"], *warnings]}
