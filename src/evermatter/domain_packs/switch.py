"""The one skill switch rule (design D10): a pack's created skills are on or off by one rule that every operation applies.

On means the status that the skill's pack file declares, or none. Off means the shipped status of the ``retired``
class. A skill is on when its pack is not disabled and no mapped collection is held for a blocking difference that the
user has not accepted. The rule runs the blocking check again before it decides, and it writes a status only where the
page still carries the status that a pack operation last wrote.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import lifecycle_statuses, record_memory, vault
from ..cli_ops import OpError
from ..set_frontmatter_field import set_frontmatter_field
from ..structured_collections import CollectionError
from . import canonical, mapped
from . import record as record_mod
from .format import KIND_COLLECTION, KIND_SKILL, Pack, read_zip

#: The reason a mapped collection part is held for differences that the pack's skill would trip over.
BLOCKING = "blocking_differences"
RETIRED_CLASS = "retired"


def off_status() -> str:
    """The status that switches a skill off: the shipped label for the retired class."""
    return lifecycle_statuses.pack_status_for_class(RETIRED_CLASS)


def kept_pack(root: Path, entry: record_mod.PackRecord) -> Pack:
    """The pack as the kept source holds it, so a check compares against the text that was installed."""
    data, _guard = vault.read_guarded_bytes(Path(root), Path(root) / entry.source)
    return read_zip(data)


def refresh_holds(root: Path, entry: record_mod.PackRecord, pack: Pack) -> list[str]:
    """Run the blocking check on every mapped collection part against its collection now; return the ids it holds."""
    held: list[str] = []
    for part_record in entry.parts.values():
        if part_record.kind != KIND_COLLECTION or part_record.disposition != record_mod.MAPPED or part_record.target is None or not part_record.in_pack:
            continue
        part = pack.part(part_record.id)
        try:
            _manifest, text = record_memory.collection_manifest(Path(root), part_record.target)
        except (CollectionError, OpError):
            part_record.held = {"reason": BLOCKING, "differences": [], "blocking": [],
                                "note": "the mapped collection no longer exists", "proposed": {}}
            held.append(part_record.id)
            continue
        found = mapped.differences(part.frontmatter, vault.parse_frontmatter(text, strict=False)[0])
        blocking = mapped.blocking(found, part_record.accepted_differences)
        if blocking:
            proposed, _revised = mapped.proposal(Path(root), part_record.target, text, part.frontmatter, blocking)
            part_record.held = {"reason": BLOCKING, "differences": [item.as_dict() for item in found],
                                "blocking": [item.key for item in blocking], "proposed": proposed}
            held.append(part_record.id)
        elif part_record.held is not None and part_record.held.get("reason") == BLOCKING:
            part_record.held = None
    return held


def apply(root: Path, record: record_mod.Record, pack: Pack, *, why: str) -> dict[str, Any]:
    """Apply the rule, committing each changed status with its pack provenance."""
    root = Path(root)
    entry = record.packs[pack.id]
    held = refresh_holds(root, entry, pack)
    on = entry.state != record_mod.DISABLED and not held
    placeholder = off_status()
    written: list[dict[str, Any]] = []
    left_alone: list[dict[str, Any]] = []
    for part_record in entry.parts.values():
        # A skill that a later version dropped is the user's own now, so no pack operation writes its status.
        if part_record.kind != KIND_SKILL or part_record.disposition != record_mod.CREATED or part_record.target is None or not part_record.in_pack:
            continue
        if not (root / part_record.target).is_file():
            left_alone.append({"part": part_record.id, "path": part_record.target, "status": None, "note": "the page no longer exists"})
            continue
        wanted = part_record.declared_status if on else placeholder
        text, guard = vault.read_guarded_text(root, root / part_record.target)
        current = _page_status(text)
        interrupted = part_record.switch_before_hash is not None and part_record.switch_before_hash == guard.expected_content_hash
        part_record.switch_before_hash = None
        if current == wanted:
            continue
        elif current == part_record.written_status or interrupted:
            # No status to restore: remove the key the placeholder added, unless the pack's own file carries an empty one.
            drop = wanted is None and canonical.STATUS_KEY not in pack.part(part_record.id).frontmatter
            # A retry may decide the opposite status. Record who wrote this status in the same governed batch.
            part_record.written_status = wanted
            part_record.switch_before_hash = guard.expected_content_hash
            set_frontmatter_field(root, path=part_record.target, field=canonical.STATUS_KEY, value=wanted, why=why, drop=drop,
                                  expected_hash=guard.expected_content_hash,
                                  _auxiliary_writes=(record_mod.planned_write(root, record),))
            record_mod.rebind_written(root, record)
            part_record.switch_before_hash = None
            written.append({"part": part_record.id, "path": part_record.target, "status": wanted})
        else:
            left_alone.append({"part": part_record.id, "path": part_record.target, "status": current,
                               "note": "the status was set by hand, so no pack operation changed it"})
    return {"on": on, "held": held, "written": written, "left_alone": left_alone}


def page_status(root: Path, page: str) -> str | None:
    """The status a skill page carries, or None when it carries none or an empty one."""
    path = root / page
    if not path.is_file():
        return None
    return _page_status(vault.read_guarded_text(root, path)[0])


def _page_status(text: str) -> str | None:
    status = vault.parse_frontmatter(text, strict=False)[0].get(canonical.STATUS_KEY)
    return status if isinstance(status, str) and status.strip() else None
