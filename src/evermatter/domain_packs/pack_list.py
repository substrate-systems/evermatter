"""The one pack list: guidance packs and installed domain packs, read from the selection file and the record.

Setup, the TUI and bootstrap show this list. Every function here only reads, so no call changes a pack, the selection
file or the record of installed packs.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import knowledge_packs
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
    """Setup and the TUI display one bounded page and direct the owner to the full list."""
    entries, warnings = [], []
    try:
        keys, more = record_mod.page_keys(Path(root))
        if more:
            warnings.append("Showing only the first page. Use pack.list for all installed domain packs.")
        for key in keys:
            try:
                raw, _ = record_mod.read_document(Path(root), key)
                pack = record_mod.parse(raw)
            except PackError as error:
                warnings.append(f"{error.reason} {error.fix}")
                continue
            entries.append({
                **_summary(raw),
                "held_parts": sum(1 for part in pack.parts.values() if part.held),
                "capabilities": [
                    {field: item[field] for field in ("id", "optional", "without_it") if field in item} for item in pack.capabilities
                ],
            })
    except PackError as error:
        warnings.append(f"{error.reason} {error.fix}")
    return sorted(entries, key=lambda entry: entry["id"]), warnings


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
        warnings.append("The installed pack summary is incomplete. Call pack.list for the installed packs.")
    return {"packs": [*entries, *domain], "warnings": warnings}


def _summary(raw: dict[str, Any]) -> dict[str, Any]:
    entry = {"kind": DOMAIN, **{field: raw[field] for field in ("id", "version", "state")}}
    if raw.get("switch_pending"):
        entry["switch_pending"] = True
    if raw.get("dropped"):
        entry["incomplete"] = raw["dropped"]
    return entry


def _domain_summary(root: Path) -> tuple[list[dict[str, Any]], bool]:
    entries = []
    remaining, size = _BOOTSTRAP_RECORD_BYTES, 0
    try:
        keys, more = record_mod.page_keys(root)
        for key in keys:
            if remaining <= 0:
                return entries, False
            raw, guard = record_mod.read_document(root, key, limit=remaining)
            remaining -= guard.expected_content_size if guard.expected_content_size is not None else remaining
            entry = _summary(raw)
            size += len(json.dumps(entry)) + 2
            if size > _BOOTSTRAP_DOMAIN_BYTES:
                return entries, False
            entries.append(entry)
    except PackError:
        return entries, False
    return entries, more is None


def page(root: Path, cursor: str | None) -> dict[str, Any]:
    """The owner can continue past a short bootstrap summary without downloading plans or skill texts."""
    try:
        if cursor is not None and (not isinstance(cursor, str) or not cursor):
            raise ValueError("empty cursor")
        keys, more = record_mod.page_keys(root, cursor or "")
    except ValueError as error:
        if isinstance(error, PackError):
            raise
        raise PackError("PACK_CURSOR_INVALID", "the pack list cursor is invalid.", "Start pack.list again without a cursor.") from error
    entries, warnings = [], []
    for key in keys:
        try:
            raw, _ = record_mod.read_document(root, key)
            entries.append(_summary(raw))
        except PackError as error:
            warnings.append(f"{error.reason} {error.fix}")
    outcome = "Some installed packs could not be read." if warnings else "The installed pack list ends here."
    if more:
        outcome = ("Some pack records could not be read. " if warnings else "") + "Pass next_cursor as cursor to pack.list for more packs."
    return {"outcome": outcome, "packs": entries, "warnings": warnings, "next_cursor": more}
