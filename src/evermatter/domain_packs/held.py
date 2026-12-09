"""Resolving a held part (design D6, D8; task 2.10): a confirmed install at the installed version applies the resolution.

A held part exists in this release only for a mapped collection with a blocking difference, because upgrade, which
holds parts the user changed, is a later batch. Every resolution ends by applying the switch rule.
"""

from __future__ import annotations

import difflib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .. import record_memory, vault
from ..audit import AuditFinding
from ..cli_ops import OpError
from ..structured_collections import CollectionError
from . import build, canonical, mapped, switch, symbols
from . import record as record_mod
from .errors import PackError
from .format import KIND_COLLECTION, Pack, read_zip
from .plan import ACCEPT, RESOLVE, TAKE_PACK, Plan

#: The review family that lists held parts, as the audit and the review queue name it.
CATEGORY = "pack_part_held"
#: A diff that the item carries is cut here and says so, so one large manifest cannot fill the queue.
DIFF_LINES = 40


def resolve(root: Path, plan: Plan, record: record_mod.Record, entry: record_mod.PackRecord) -> dict[str, Any]:
    """Apply each resolution of the plan to its held part, apply the switch rule, and record the outcome."""
    pack = plan.pack
    root = Path(root)
    said: list[str] = []
    for item in plan.parts:
        if item.action != RESOLVE:
            continue
        landed = entry.parts[item.id]
        verb = item.detail["resolution"]
        if landed.kind != KIND_COLLECTION or landed.disposition != record_mod.MAPPED:
            raise PackError("PACK_RESOLUTION_INVALID", f"{item.id!r} is not a mapped collection, and only those are held in this release.",
                            "Remove it from the resolutions.", part=item.id)
        part = pack.part(item.id)
        if verb == ACCEPT:
            landed.accepted_differences = sorted({*landed.accepted_differences, *item.detail["accepted"]})
            said.append(f"Accepted {len(item.detail['accepted'])} difference(s) for {item.id}: the pack's skill may fail to write rows "
                        "until you adapt the skill or the collection.")
        elif verb == TAKE_PACK:
            said.append(_take_pack(root, pack, entry, landed, part))
        else:
            said.append(f"Kept your {item.id} collection as it is.")
        _rebase(root, pack, entry, landed)
    summary = switch.apply(root, entry, pack, why=f"pack {pack.id} {pack.version}: resolve held parts")
    record_mod.write(root, record)
    held = summary["held"]
    outcome = " ".join(said) + (f" Skills stay off until {', '.join(held)} is resolved." if held else " The pack's skills are on.")
    return {"outcome": outcome, "held": held, "diagnostics": {"plan_id": plan.plan_id, "switch": summary}}


def _take_pack(root: Path, pack: Pack, entry: record_mod.PackRecord, landed: record_mod.PartRecord, part: Any) -> str:
    """Add the optional pack fields that ``validate`` accepts to the mapped collection; never the pack's whole manifest."""
    _manifest, text = record_memory.collection_manifest(root, landed.target)
    found = mapped.differences(part.frontmatter, _front(text))
    proposed, revised = mapped.proposal(root, landed.target, text, part.frontmatter, found)
    if revised is None:
        return f"The pack has no optional field to add to your {landed.id} collection; it was left as it is."
    guards = record_memory.record_memory(root, action="inspect", collection=landed.target)["lifecycle_guards"]
    record_memory.record_memory(root, action="revise", collection=landed.target, manifest_text=revised,
                                why=f"pack {pack.id} {pack.version}: add the pack's optional fields {', '.join(sorted(proposed))}", **guards)
    return f"Added {', '.join(sorted(proposed))} to your {landed.id} collection."


def _front(text: str) -> dict[str, Any]:
    return build.page_parts(text)[0]


def _rebase(root: Path, pack: Pack, entry: record_mod.PackRecord, landed: record_mod.PartRecord) -> None:
    """Record the pack's version of the part as its base, as every resolution does."""
    identities, methods, links = build.symbols_from_record(root, pack, entry)
    part = pack.part(landed.id)
    landed.base_hash = canonical.collection(build.resolved_front(part, identities, methods), symbols.resolve_prose(part.body, links))
    landed.base_version = pack.version


# --- the review family ----------------------------------------------------------------------------------------------


def findings(vault_root: Path) -> tuple[list[AuditFinding], str | None]:
    """One finding per part that the record holds, read from the record alone. Coverage is ``unknown`` when the record is unreadable."""
    root = Path(vault_root)
    try:
        record = record_mod.read(root)
    except PackError:
        return [], "unknown"
    found: list[AuditFinding] = []
    for entry in record.packs.values():
        for part_record in entry.parts.values():
            if part_record.held is not None:
                found.append(_finding(root, entry, part_record))
    return found, None


def _finding(root: Path, entry: record_mod.PackRecord, part_record: record_mod.PartRecord) -> AuditFinding:
    held = part_record.held or {}
    page = _page_of(entry, part_record)
    user = _user_lines(root, page)
    base = pack = _pack_lines(root, entry, part_record)
    blocking = ", ".join(held.get("blocking", [])) or "the differences"
    resolve = (f'Call pack.preview with the pack source and the resolution {{"{part_record.id}": {{"take_pack": true}}}}, then pack.install with its plan_id. '
               f'Use "take_pack" to add the pack\'s optional fields to your collection, "keep_mine" to keep it as it is, '
               f'or "accept_differences" to accept {blocking}.')
    return AuditFinding(
        category=CATEGORY, severity="warn", path=page,
        detail=(f"Pack {entry.id} {entry.version} holds part {part_record.id}: {held.get('reason', 'it differs from the pack')}, "
                f"so the pack's skills stay off."),
        proposed_fix=resolve,
        meta={"pack": entry.id, "part": part_record.id, "pack_version": entry.version, "base_version": part_record.base_version,
              "reason": held.get("reason"), "blocking": held.get("blocking", []), "proposed": held.get("proposed", {}),
              # Both versions are read from pages and the kept source, never from the store, so the review runs on any thread.
              "diff": {"base_to_yours": _diff(base, user, "the page of your part"), "base_to_pack": _diff(base, pack, "the kept source")}},
    )


def _page_of(entry: record_mod.PackRecord, part_record: record_mod.PartRecord) -> str:
    """The page that the held part stands on, as the recorded plan names it."""
    pages = {item["id"]: item["page"] for item in entry.plan.get("parts", []) if item.get("page")}
    return str(pages.get(part_record.id) or part_record.target)


def _user_lines(root: Path, page: str) -> list[str] | None:
    """The part's text as lines from its page; None when the page cannot be read."""
    try:
        text = vault.read_guarded_text(root, root / page)[0]
        return _lines(*build.page_parts(text))
    except (CollectionError, OpError, OSError, ValueError):
        return None


def _lines(front: Mapping[str, Any], body: str) -> list[str]:
    visible = {key: value for key, value in front.items() if key not in canonical.SYSTEM_AND_STORAGE}
    return json.dumps(visible, indent=1, sort_keys=True, ensure_ascii=False, default=str).splitlines() + ["---", *body.strip().splitlines()]


def _pack_lines(root: Path, entry: record_mod.PackRecord, part_record: record_mod.PartRecord) -> list[str] | None:
    """The pack's text of the part as the kept source holds it, with symbols resolved as the record's targets resolve them."""
    try:
        data, _guard = vault.read_guarded_bytes(root, root / entry.source)
        pack = read_zip(data)
        part = pack.part(part_record.id)
        identities, methods, links = build.symbols_from_record(root, pack, entry)
    except (OSError, PackError, KeyError, ValueError, OpError, CollectionError):
        return None
    return _lines(build.resolved_front(part, identities, methods), symbols.resolve_prose(part.body, links))


def _diff(old: list[str] | None, new: list[str] | None, new_name: str) -> dict[str, Any]:
    """A bounded unified diff; an unreadable side is said so, and never shown as an empty difference."""
    if old is None or new is None:
        return {"lines": [], "cut": 0, "unreadable": f"{new_name} or the kept source could not be read"}
    lines = list(difflib.unified_diff(old, new, "base", "other", n=1, lineterm=""))
    return {"lines": lines[:DIFF_LINES], "cut": max(0, len(lines) - DIFF_LINES)}
