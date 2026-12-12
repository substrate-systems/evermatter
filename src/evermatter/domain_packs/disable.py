"""Disable and enable (design D10; task 3.1): change the pack's disabled mark, then apply the one switch rule.

Neither operation touches a collection, a row, a view, a vocabulary entry or a skill that the user mapped. A skill that a
pack created changes only through ``switch.apply``, which writes a status where the page still carries the last status a
pack operation wrote.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import record as record_mod
from . import switch
from .errors import WAY_OUT, PackError

DISABLE, ENABLE = record_mod.DISABLE_ACTION, record_mod.ENABLE_ACTION


def disable(root: Path, pack_id: str) -> dict[str, Any]:
    """Mark ``pack_id`` disabled and switch its created skills off; the data stays."""
    return _set_mark(Path(root), pack_id, DISABLE)


def enable(root: Path, pack_id: str) -> dict[str, Any]:
    """Clear the disabled mark of ``pack_id``; its skills return to the status their pack file declares unless a part is held."""
    return _set_mark(Path(root), pack_id, ENABLE)


def _set_mark(root: Path, pack_id: str, action: str) -> dict[str, Any]:
    record = record_mod.read(root)
    entry = _installed(record, pack_id, action)
    # An unfinished install or upgrade is the one state that disable also settles: it drops the unfinished plan, so a refusal that only the commit
    # makes never leaves a pack that nothing can move. Parts that landed stay; the skills go off.
    if action == ENABLE and entry.dropped is not None:
        raise PackError("PACK_DROPPED", f"the {entry.dropped} of {entry.id} {entry.version} was dropped, so the pack is not complete and stays off.",
                        f"Fix the source, raise its version above {entry.version}, preview and run pack.upgrade, then call pack.enable.", pack=pack_id)
    unfinished = action == DISABLE and (entry.state in (record_mod.INSTALLING, record_mod.UPGRADING) or entry.switch_pending in ("install", "upgrade"))
    # Parts missing means the pack is incomplete. A stop at the close step has landed every part, so only its skills' switch was unfinished.
    incomplete = entry.dropped or ("upgrade" if entry.state == record_mod.UPGRADING else "install" if entry.state == record_mod.INSTALLING else None)
    # Switching off reads no pack text, so a missing kept source cannot keep a skill on; switching on checks the held collections.
    pack = switch.kept_pack(root, entry) if action == ENABLE else None
    target = record_mod.DISABLED if action == DISABLE else record_mod.INSTALLED
    changed = entry.state != target
    if entry.switch_pending is None or unfinished:
        # Persist intent before touching any skill. The final state is published only after those writes settle.
        entry.switch_pending = action
        record = record_mod.write(root, record)
        entry = record.packs[pack_id]
    if unfinished and incomplete is not None:
        entry.dropped = incomplete
    summary = switch.apply(root, record, pack, pack_id=pack_id, why=f"pack {pack_id} {entry.version}: {action}", enabled=action == ENABLE)
    entry.state = target
    entry.switch_pending = None
    record_mod.write(root, record)
    title = pack.title if pack is not None else _title(root, entry)
    result = _result(title, action, changed, summary)
    if unfinished and incomplete is not None:
        result["outcome"] = (f"Switched off {title}. The unfinished {incomplete} was dropped and the parts that landed stay as they are, "
                             "so the pack is not complete and stays off. To use it, fix its source, raise its version, run pack.upgrade, then pack.enable.")
    elif unfinished:
        result["outcome"] += " The unfinished switch was completed: every part had landed, so pack.enable switches the pack back on."
    return result


def _title(root: Path, entry: record_mod.PackRecord) -> str:
    """The pack's title for the result when its kept source is readable, else its id; the switch itself never waits on it."""
    try:
        return switch.kept_pack(root, entry).title
    except PackError:
        return entry.id


def _installed(record: record_mod.Record, pack_id: str, action: str) -> record_mod.PackRecord:
    entry = record.pack(pack_id)
    if entry is None:
        installed = ", ".join(sorted(record.packs)) or "none"
        raise PackError("PACK_NOT_INSTALLED", f"no pack named {pack_id!r} is installed (installed: {installed}).",
                        f"Pass the id of an installed pack to pack.{action}.", pack=pack_id)
    if action == DISABLE:
        return entry  # disable reads no pack text and writes only the retired status, so no pending step can make it unsafe
    if entry.switch_pending is not None and entry.switch_pending != action:
        pending = entry.switch_pending
        resume = (f"Run pack.{pending} for {entry.id} first." if pending in (DISABLE, ENABLE)
                  else f"Run pack.{pending} with the original source and plan_id, then call pack.{action}.{WAY_OUT}")
        raise PackError("PACK_NOT_SETTLED", f"{entry.id} {entry.version} still needs to finish switching its skills.",
                        resume, pack=pack_id)
    if entry.state not in (record_mod.INSTALLED, record_mod.DISABLED):
        raise PackError("PACK_NOT_SETTLED", f"{entry.id} {entry.version} is still {entry.state}, so its skills are not switched yet.",
                        f"Run pack.{'upgrade' if entry.state == record_mod.UPGRADING else 'install'} again with the same source and plan_id to finish it, "
                        f"then call pack.{action}.{WAY_OUT}",
                        pack=pack_id, state=entry.state)
    return entry


def _result(title: str, action: str, changed: bool, summary: dict[str, Any]) -> dict[str, Any]:
    written, held, kept = summary["written"], summary["held"], summary["left_alone"]
    on_by_hand = any(item.get("cause") == "set_by_hand" and not item.get("off") for item in kept)
    off_by_hand = any(item.get("cause") == "set_by_hand" and item.get("off") for item in kept)
    if action == DISABLE and on_by_hand:
        outcome = (f"{title} is marked disabled, but a skill stays on because its status was set by hand. "
                   "Every collection, row, view and vocabulary entry stays and reads as before; pack.enable clears the mark.")
    elif action == DISABLE:
        outcome = (f"Switched off {title}. "
                   "Every collection, row, view and vocabulary entry stays and reads as before; pack.enable switches it back on."
                   if changed or written else f"{title} is already switched off; nothing changed.")
    elif action == ENABLE and off_by_hand and not held:
        outcome = (f"{title} is enabled, but a skill stays off because its status was set by hand. "
                   "Change that status yourself to switch it on.")
    elif held:
        outcome = (f"{title} is enabled, but its skills stay off: {', '.join(held)} differs from the collection it was mapped onto. "
                   "Review the held part to switch them on.")
    else:
        outcome = (f"Switched on {title}."
                   if changed or written else f"{title} is already switched on; nothing changed.")
    if kept:
        outcome += " " + " ".join(f"{item['path']}: {item['note']}." for item in kept)
    return {"outcome": outcome, "held": held, "diagnostics": {"switch": summary}}
