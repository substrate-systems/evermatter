"""The one skill switch rule (design D10): a pack's created skills are on or off by one rule that every operation applies.

On means the status that the skill's pack file declares, or none. Off means the shipped status of the ``retired``
class. A skill is on when its pack is not disabled and no mapped collection is held for a blocking difference that the
user has not accepted. The rule runs the blocking check again before it decides, and it writes a status only where the
page still carries the status that a pack operation last wrote.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import lifecycle_statuses, memory_refs, record_memory, skill_block, vault, vault_skills
from ..cli_ops import OpError
from ..set_frontmatter_field import SetFrontmatterError, set_frontmatter_field
from ..structured_collections import CollectionError
from . import canonical, mapped, yaml_text
from . import record as record_mod
from .errors import PackError
from .format import KIND_COLLECTION, KIND_SKILL, Pack
from .source import read_kept_version

#: The reason a mapped collection part is held for differences that the pack's skill would trip over.
BLOCKING = "blocking_differences"
RETIRED_CLASS = "retired"


def off_status() -> str:
    """The status that switches a skill off: the shipped label for the retired class."""
    return lifecycle_statuses.pack_status_for_class(RETIRED_CLASS)


def kept_pack(root: Path, entry: record_mod.PackRecord) -> Pack:
    """The pack as the kept source holds it, so a check compares against the text that was installed."""
    return read_kept_version(Path(root), entry, entry.version)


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
        found = mapped.differences(part.frontmatter, yaml_text.frontmatter(text, strict=False)[0])
        blocking = mapped.blocking(found, part_record.accepted_differences)
        if blocking:
            previous = part_record.held or {}
            if previous.get("reason") == BLOCKING and previous.get("blocking") == [item.key for item in blocking]:
                proposed = previous.get("proposed", {})  # the proposal revalidates every row, so it is recomputed only when the blocking set changes
            else:
                proposed, _revised = mapped.proposal(Path(root), part_record.target, text, part.frontmatter, blocking)
            part_record.held = {"reason": BLOCKING, "differences": [item.as_dict() for item in found],
                                "blocking": [item.key for item in blocking], "proposed": proposed}
            held.append(part_record.id)
        elif part_record.held is not None and part_record.held.get("reason") == BLOCKING:
            part_record.held = None
    return held


def apply(root: Path, record: record_mod.Record, pack: Pack | None, *, why: str, enabled: bool | None = None,
          pack_id: str | None = None) -> dict[str, Any]:
    """Apply the rule, committing each changed status with its pack provenance.

    Switching off needs no pack text: with ``pack`` None every created skill takes the off status and no collection is checked,
    so a missing kept source never leaves a skill on.
    """
    root = Path(root)
    entry = record.packs[pack.id if pack is not None else str(pack_id)]
    if pack is None and enabled is not False:
        raise ValueError("a switch that reads no pack text can only switch off")
    held = [] if pack is None else refresh_holds(root, entry, pack)
    on = (entry.state != record_mod.DISABLED if enabled is None else enabled) and not held
    placeholder = off_status()
    written: list[dict[str, Any]] = []
    left_alone: list[dict[str, Any]] = []
    for part_record in entry.parts.values():
        # A skill that a later version dropped is the user's own now, so no pack operation writes its status.
        if part_record.kind != KIND_SKILL or part_record.disposition != record_mod.CREATED or part_record.target is None or not part_record.in_pack:
            continue
        page = find_skill(root, part_record)
        if page is None:
            left_alone.append({"part": part_record.id, "path": part_record.target, "status": None,
                               "note": "the installed skill no longer has a live skill page", "cause": "missing_page"})
            continue
        path, text, guard = page
        part_record.target = path
        part_record.skill_identity = memory_refs.identity_from_markdown(text)
        # A temporarily invalid description can be repaired later, so the recorded skill still needs its status switched.
        wanted = part_record.declared_status if on else placeholder
        current = _page_status(text)
        interrupted = part_record.switch_before_hash is not None and part_record.switch_before_hash == guard.expected_content_hash
        part_record.switch_before_hash = None
        if current == wanted:
            continue
        elif current == part_record.written_status or interrupted:
            # No status to restore: remove the key the placeholder added, unless the pack's own file carries an empty one.
            drop = wanted is None and pack is not None and canonical.STATUS_KEY not in pack.part(part_record.id).frontmatter
            # A retry may decide the opposite status. Record who wrote this status in the same governed batch.
            part_record.written_status = wanted
            part_record.switch_before_hash = guard.expected_content_hash
            try:
                set_frontmatter_field(root, path=path, field=canonical.STATUS_KEY, value=wanted, why=why, drop=drop,
                                      expected_hash=guard.expected_content_hash,
                                      _auxiliary_writes=(record_mod.planned_write(root, record),))
            except SetFrontmatterError as error:
                raise PackError(error.code, error.reason, f"Check {path}, then repeat the pack operation.") from error
            record_mod.rebind_written(root, record)
            part_record.switch_before_hash = None
            written.append({"part": part_record.id, "path": part_record.target, "status": wanted})
        else:
            # Whether the hand-set status leaves the skill off is the lifecycle class's answer, never a comparison of status keys.
            skill, off = skill_block.identify(root, path, yaml_text.frontmatter(text, strict=False)[0])
            off = off or skill is None  # A page that is no skill serves nothing, so nothing of it is on.
            left_alone.append({"part": part_record.id, "path": part_record.target, "status": current, "off": off,
                               "note": "the status was set by hand, so no pack operation changed it", "cause": "set_by_hand"})
    return {"on": on, "held": held, "written": written, "left_alone": left_alone}


def _read_skill(root: Path, path: str, identity: str | None) -> tuple[str, str, vault.PathGuard] | None:
    try:
        text, guard = vault.read_guarded_text(root, root / path)
    except (OSError, UnicodeError, vault.PathGuardError, vault.VaultPathError):
        return None
    if identity is not None and memory_refs.identity_from_markdown(text) != identity:
        return None
    return path, text, guard


def find_skill(root: Path, part: record_mod.PartRecord) -> tuple[str, str, vault.PathGuard] | None:
    """Keep the original path fast, and verify any move through the published identity map."""
    path = str(part.target)
    page = _read_skill(root, path, part.skill_identity) if vault_skills.is_skill_file(path) else None
    if page is not None:
        return page
    owners = (memory_refs.owners_without_walk(root, memory_refs.memory_ref(part.skill_identity))
              if part.skill_identity else None)
    if owners == ():
        return None
    if owners is not None and len(owners) == 1 and owners[0] != path:
        page = _read_skill(root, owners[0], part.skill_identity)
        if page is not None:
            return page if vault_skills.is_skill_file(owners[0]) else None
    raise PackError("PACK_SWITCH_SKILL_UNVERIFIED", f"The current page for skill {part.id!r} could not be verified.",
                    f"Check {path}. If it moved, let the serving vault index its new path, then repeat the pack operation.",
                    part=part.id, path=path)


def page_status(root: Path, page: str) -> str | None:
    """The status a skill page carries, or None when it carries none or an empty one."""
    path = root / page
    if not path.is_file():
        return None
    return _page_status(vault.read_guarded_text(root, path)[0])


def _page_status(text: str) -> str | None:
    status = yaml_text.frontmatter(text, strict=False)[0].get(canonical.STATUS_KEY)
    return status if isinstance(status, str) and status.strip() else None
