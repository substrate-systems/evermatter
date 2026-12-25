"""Disable and enable (design D10; task 3.1): change the pack's disabled mark, then apply the one switch rule.

Neither operation touches a collection, a row, a view, a vocabulary entry or a skill that the user mapped. A skill that a
pack created changes only through ``switch.apply``, which writes a status where the page still carries the last status a
pack operation wrote.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import writer_lease
from ..cli_ops import OpError
from . import record as record_mod
from . import switch
from .errors import WAY_OUT, PackError, Pause

DISABLE, ENABLE = record_mod.DISABLE_ACTION, record_mod.ENABLE_ACTION
#: The detail of an error that stopped a switch after a commit: how far it came, and the call that ends it.
UNFINISHED = "unfinished_switch"


def disable(root: Path, pack_id: str) -> dict[str, Any]:
    """Mark ``pack_id`` disabled and switch its created skills off; the data stays."""
    return _set_mark(Path(root), pack_id, DISABLE)


def enable(root: Path, pack_id: str) -> dict[str, Any]:
    """Clear the disabled mark of ``pack_id``; its skills return to the status their pack file declares unless a part is held."""
    return _set_mark(Path(root), pack_id, ENABLE)


def _set_mark(root: Path, pack_id: str, action: str) -> dict[str, Any]:
    record = record_mod.read(root, pack_id)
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
    if entry.switch_pending != action:
        # Keep the recovery decision with the intent, including when disable supersedes an interrupted enable.
        entry.switch_pending = action
        entry.dropped = incomplete
        entry.completed.clear()
        entry.taking.clear()
        record = record_mod.write(root, record)
        entry = record.installed()
    title = pack.title if pack else entry.title or entry.id
    done: list[str] = []
    try:
        summary = switch.apply(root, record, pack, pack_id=pack_id, why=f"pack {pack_id} {entry.version}: {action}", enabled=action == ENABLE,
                               done=done)
        entry.state = target
        entry.switch_pending = None
        record_mod.write(root, record)
    except Pause as pause:
        result = pause.result(action, entry)
        result["outcome"] = f"{_progress(title, done)} {result['outcome']}"
        return result
    except (PackError, OpError) as error:
        if writer_lease.active_mutation_committed():
            error.details[UNFINISHED] = (_progress(title, done), f"Run pack.{action} again for {entry.id} to finish.")
        raise
    if incomplete:
        outcome = (f"{title} is marked disabled. The unfinished {incomplete} was dropped. The parts that landed stay as they are. "
                   "To complete the pack, fix its source, raise its version, run pack.upgrade, then pack.enable.")
        return {"outcome": outcome + switch.exceptions(summary), "held": summary["held"], "diagnostics": {"switch": summary}}
    result = _result(title, action, changed, summary)
    if unfinished:
        result["outcome"] += " The unfinished switch was settled. You can run pack.enable again."
    return result


def _progress(title: str, done: list[str]) -> str:
    """How far a switch came that did not reach its end, in words that the caller can repeat."""
    reached = f"Skills that are done: {', '.join(sorted(done))}." if done else "No skill is done yet."
    return f"The switch of {title} is not finished. {reached}"


def _installed(record: record_mod.Record, pack_id: str, action: str) -> record_mod.PackRecord:
    entry = record.entry
    if entry is None:
        raise PackError("PACK_NOT_INSTALLED", f"no pack named {pack_id!r} is installed.",
                        f"Use pack.list to find the installed pack id for pack.{action}.", pack=pack_id)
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
    elif action == DISABLE and kept:
        outcome = f"{title} is marked disabled. Your data stays in place. Run pack.enable to clear the mark."
    elif action == DISABLE:
        outcome = (f"Switched off {title}. "
                   "Every collection, row, view and vocabulary entry stays and reads as before; pack.enable switches it back on."
                   if changed or written else f"{title} is already switched off; nothing changed.")
    elif action == ENABLE and off_by_hand and not held:
        outcome = (f"{title} is enabled, but a skill stays off because its status was set by hand. "
                   "Change that status yourself to switch it on.")
    elif held:
        outcome = f"{title} is enabled. Managed skills stay off until you resolve {', '.join(held)}."
    elif kept:
        outcome = f"{title} is marked enabled."
    else:
        outcome = (f"Switched on {title}."
                   if changed or written else f"{title} is already switched on; nothing changed.")
    outcome += switch.exceptions(summary)
    return {"outcome": outcome, "held": held, "diagnostics": {"switch": summary}}
