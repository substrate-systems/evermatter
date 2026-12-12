"""The one pack list: guidance packs and installed domain packs, read from the selection file and the record.

Setup, the TUI and bootstrap show this list. Every function here only reads, so no call changes a pack, the selection
file or the record of installed packs.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .. import knowledge_packs, vault
from ..governance import egress
from ..governance.principal import RequestPrincipal
from . import record as record_mod
from .errors import PackError

# The two kinds a pack list entry has: a closed set that this module defines.
GUIDANCE, DOMAIN = "guidance", "domain"
# A guidance pack is selected or only offered by the product; a domain pack shows the state its record holds.
SELECTED, AVAILABLE = "selected", "available"
# Session startup uses this much input and output at most, regardless of the pack catalogue's size.
_BOOTSTRAP_RECORD_BYTES = 128 * 1024
_BOOTSTRAP_DOMAIN_BYTES = 1024


def domain_state_label(entry: dict[str, Any]) -> str:
    return "switch pending" if entry.get("switch_pending") else str(entry["state"])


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
            **({"switch_pending": True} if pack.switch_pending else {}),
            **({"incomplete": pack.dropped} if pack.dropped else {}),
            "held_parts": sum(1 for part in pack.parts.values() if part.held),
            "capabilities": [
                {key: item[key] for key in ("id", "optional", "without_it") if key in item} for item in pack.capabilities
            ],
        }
        for pack in held.packs.values()
    ]
    return sorted(entries, key=lambda entry: entry["id"]), []


def one_list(root: Path | str, *, selection: dict | None = None) -> dict[str, Any]:
    """Every pack with its kind and state: the guidance packs of the catalogue, then the installed domain packs.

    A caller that already read the selection passes it as ``selection``.
    """
    selection = selection if selection is not None else knowledge_packs.selected_pack_state(root)
    domain, warnings = domain_packs(root)
    return {"packs": [*_guidance(selection), *domain], "warnings": [*selection["warnings"], *warnings]}


def _guidance(selection: dict, *, selected_only: bool = False) -> list[dict[str, Any]]:
    chosen = set(selection["selected_pack_ids"])
    return [
        {"kind": GUIDANCE, "id": pack["id"], "name": pack["name"], "state": SELECTED if pack["id"] in chosen else AVAILABLE}
        for pack in knowledge_packs.list_builtin_packs()
        if not selected_only or pack["id"] in chosen
    ]


def bootstrap_list(root: Path, selection: dict, principal: RequestPrincipal, *, selected_only: bool) -> dict[str, Any]:
    """Give the owner a bounded state summary. Pack details stay on the pack and setup surfaces."""
    entries = _guidance(selection, selected_only=selected_only)
    warnings = list(selection["warnings"])
    if not egress.unrestricted_content_access(root, principal):
        return {"packs": entries, "warnings": warnings}
    domain, complete = _domain_summary(root)
    if not complete:
        warnings.append("The installed pack summary is incomplete. Open the pack list in Evermatter setup for details.")
    return {"packs": [*entries, *domain], "warnings": warnings}


def _domain_summary(root: Path) -> tuple[list[dict[str, Any]], bool]:
    rel = record_mod.record_rel()
    if not os.path.lexists(root / rel):
        return [], True
    try:
        raw, _ = vault.read_bounded_guarded_bytes(root, rel, limit=_BOOTSTRAP_RECORD_BYTES)
        packs = record_mod.decode_packs(raw)
        entries = []
        size = 0
        for key in sorted(packs):
            pack = record_mod.pack_document(packs[key])
            entry = {"kind": DOMAIN, **{field: pack[field] for field in ("id", "version", "state")}}
            if packs[key].get("switch_pending"):
                entry["switch_pending"] = True
            if packs[key].get("dropped"):
                entry["incomplete"] = pack["dropped"]
            size += len(json.dumps(entry)) + 2
            if size > _BOOTSTRAP_DOMAIN_BYTES:
                return entries, False
            entries.append(entry)
    except (OSError, ValueError, TypeError, KeyError, vault.VaultPathError):
        return [], False
    return entries, True
