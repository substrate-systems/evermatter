"""The one skill switch rule (design D10): a pack's created skills are on or off by one rule that every operation applies.

On means the status that the skill's pack file declares, or none. Off means the shipped status of the ``retired``
class. A skill is on when its pack is not disabled and no collection has an unresolved hold. The rule runs the blocking check again before it decides, and it writes a status only where the
page still carries the status that a pack operation last wrote.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import lifecycle_statuses, memory_refs, skill_block, vault, vault_skills
from ..cli_ops import OpError
from ..set_frontmatter_field import SetFrontmatterError, set_frontmatter_field
from ..structured_collections import CollectionError
from . import build, canonical, collisions, mapped, yaml_text
from . import record as record_mod
from .errors import PackError, checkpoint, raise_if_busy
from .format import KIND_COLLECTION, KIND_SKILL, Pack
from .source import read_kept_version

#: The reason a mapped collection part is held for differences that the pack's skill would trip over.
BLOCKING = mapped.BLOCKING
RETIRED_CLASS = "retired"


def off_status() -> str:
    """The status that switches a skill off: the shipped label for the retired class."""
    return lifecycle_statuses.pack_status_for_class(RETIRED_CLASS)


def kept_pack(root: Path, entry: record_mod.PackRecord) -> Pack:
    """The pack as the kept source holds it, so a check compares against the text that was installed."""
    return read_kept_version(Path(root), entry, entry.version)


def refresh_holds(root: Path, entry: record_mod.PackRecord, pack: Pack) -> list[str]:
    """Created collections keep their revision holds. Recheck mapped ones against the current manifest."""
    held: list[str] = []
    inventory = collisions.Inventory(root)
    pages = entry.part_pages()
    identities, methods, links = build.symbols_from_record(root, pack, entry)
    active = [(part, part.target) for part in entry.parts.values()
              if part.kind == KIND_COLLECTION and part.target is not None and part.in_pack]
    stored = inventory.mapped_store_texts(target for part, target in active if part.disposition == record_mod.MAPPED)
    for part_record, target in active:
        if part_record.disposition != record_mod.MAPPED:
            if part_record.held:
                held.append(part_record.id)
            continue
        part = pack.part(part_record.id)
        if target in stored:
            text = stored[target]
        else:
            try:
                _manifest, text = inventory.resolve(target, recorded_page=pages.get(part_record.id))
            except (CollectionError, OpError) as error:
                # A busy store says nothing about the collection: report it as busy, never as a hold the owner must resolve.
                raise_if_busy(error)
                text = None
        if text is None:
            part_record.held = {"reason": BLOCKING, "differences": [], "blocking": [],
                                "note": "the mapped collection could not be verified", "proposed": {}}
            held.append(part_record.id)
            continue
        front = build.resolved_front(part, identities, methods, links)
        hold, _ = mapped.assessment(front, yaml_text.frontmatter(text, strict=False)[0], part_record.accepted_differences)
        if hold or (part_record.held or {}).get("reason") == BLOCKING:
            part_record.held = hold
        if hold:
            held.append(part_record.id)
    return held


def apply(root: Path, record: record_mod.Record, pack: Pack | None, *, why: str, enabled: bool | None = None,
          pack_id: str | None = None, retained: set[str] | None = None, done: list[str] | None = None) -> dict[str, Any]:
    """Apply the rule, committing each changed status with its pack provenance.

    Switching off needs no pack text: with ``pack`` None every created skill takes the off status and no collection is checked,
    so a missing kept source never leaves a skill on. ``done`` gains the id of each skill that has its status, so a caller
    whose switch stops can say how far it came.
    """
    done = [] if done is None else done
    root = Path(root)
    entry = record.installed()
    if pack is None and enabled is not False:
        raise ValueError("a switch that reads no pack text can only switch off")
    held = [] if pack is None else refresh_holds(root, entry, pack)
    on = (entry.state != record_mod.DISABLED if enabled is None else enabled) and not held
    placeholder = off_status()
    written: list[dict[str, Any]] = []
    left_alone: list[dict[str, Any]] = []
    pending = []
    restoring: dict[str, list[str]] = {}
    for part_record in entry.parts.values():
        # A skill that a later version dropped is the user's own now, so no pack operation writes its status.
        if part_record.kind != KIND_SKILL or part_record.target is None or not part_record.in_pack:
            continue
        if retained is not None and part_record.id not in retained:
            continue
        if part_record.disposition == record_mod.MAPPED:
            left_alone.append({"part": part_record.id, "path": part_record.target, "cause": "mapped",
                               "note": "you manage this mapped skill separately and it may still be on"})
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
        if current == wanted and (current == part_record.written_status or interrupted):
            # A superseding switch may keep the pre-write bytes after only the earlier record landed.
            part_record.written_status = current
            part_record.switch_before_hash = None
            done.append(part_record.id)
            continue
        if current == part_record.written_status or interrupted:
            pending.append((part_record, path, guard, wanted))
            if on:
                front = yaml_text.frontmatter(text, strict=False)[0]
                front[canonical.STATUS_KEY] = wanted
                skill, off = skill_block.identify(root, path, front)
                if skill and not off:
                    restoring.setdefault(skill.name, []).append(path)
        else:
            part_record.switch_before_hash = None
            # Whether the hand-set status leaves the skill off is the lifecycle class's answer, never a comparison of status keys.
            skill, off = skill_block.identify(root, path, yaml_text.frontmatter(text, strict=False)[0])
            off = off or skill is None  # A page that is no skill serves nothing, so nothing of it is on.
            left_alone.append({"part": part_record.id, "path": part_record.target, "status": current, "off": off,
                               "note": f"the status was set by hand and the skill stays {'off' if off else 'on'}", "cause": "set_by_hand"})
    # Check the whole set before restoring any status. A different skill can take a name while this pack is off.
    live = collisions.live_skill_names(root, list(restoring))
    for name, paths in restoring.items():
        others = [path for path in live.paths(name) if path != paths[0]]
        if len(paths) > 1 or others:
            conflict = paths[1] if len(paths) > 1 else others[0]
            raise PackError("PACK_SKILL_CONFLICT", f"Restoring {paths[0]} would duplicate the skill name {name!r} at {conflict}.",
                            "Give the two skills different names, then repeat the pack operation.", path=paths[0], conflict=conflict)
    for part_record, path, guard, wanted in pending:
        checkpoint()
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
        done.append(part_record.id)
    return {"on": on, "held": held, "written": written, "left_alone": left_alone, "name_check_complete": live.checked}


NAME_CHECK_INCOMPLETE = "The catalogue could not check every skill name for duplicates."


def exceptions(summary: dict[str, Any]) -> str:
    """Identify skills the pack could not switch or that the owner controls."""
    warning = "" if summary["name_check_complete"] else " " + NAME_CHECK_INCOMPLETE
    return warning + "".join(f" {item['path']}: {item['note']}." for item in summary["left_alone"])


def _read_skill(root: Path, path: str, identity: str | None, limit: int | None) -> tuple[str, str, vault.PathGuard] | None:
    try:
        if limit is None:
            text, guard = vault.read_guarded_text(root, root / path)
        else:
            raw, guard = vault.read_bounded_guarded_bytes(root, path, limit=limit)
            text = raw.decode("utf-8")
    except (OSError, UnicodeError, vault.PathGuardError, vault.VaultPathError):
        return None
    if identity is not None and memory_refs.identity_from_markdown(text) != identity:
        return None
    return path, text, guard


def find_skill(root: Path, part: record_mod.PartRecord, *, limit: int | None = None) -> tuple[str, str, vault.PathGuard] | None:
    """Keep the original path fast, and verify any move through the published identity map."""
    path = str(part.target)
    page = _read_skill(root, path, part.skill_identity, limit) if vault_skills.is_skill_file(path) else None
    if page is not None:
        return page
    owners = (memory_refs.owners_without_walk(root, memory_refs.memory_ref(part.skill_identity))
              if part.skill_identity else None)
    if owners == ():
        return None
    if owners is not None and len(owners) == 1 and owners[0] != path:
        page = _read_skill(root, owners[0], part.skill_identity, limit)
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
