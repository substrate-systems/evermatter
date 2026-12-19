"""Upgrade (design D9, D10; tasks 5.1 to 5.3): move an installed pack to a higher version, part by part, never over the user's own.

Each part that the vault holds is compared three ways (``compare.decide``). The plan shows the decision without reading a
row, so a preview stays as cheap as an install's. The run decides again with the vault as it is then, so a part that an
interrupted run already moved is kept, and a collection change applies only when the guarded revise's own dry run accepts it.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from .. import automatic_collection, vault
from ..cli_ops import OpError
from ..structured_collections import CollectionError
from . import apply, build, canonical, collisions, compare, held, install, switch, vocab
from . import plan as plan_mod
from . import record as record_mod
from .errors import WAY_OUT, PackError, checkpoint, raise_if_busy
from .format import KIND_COLLECTION, KIND_SKILL, KIND_VOCABULARY, Pack, Part, is_higher
from .plan import CREATE, GONE, MAP_ACTION, PRESENT, RESOLVE, SKIP_ACTION, PartPlan, Plan
from .source import REMOTE, OpenedSource, open_source, read_kept_version

#: A page that cannot be read as a skill is no spelling of any pack text, so a comparison holds it.
UNREADABLE = "unreadable"


def upgrade(root: Path, source: object, resolutions: object = None, plan_id: str | None = None, *, surface: str = REMOTE) -> dict[str, Any]:
    """Apply the confirmed upgrade plan for ``source``, or finish the recorded one."""
    root = Path(root)
    opened = open_source(root, source, surface=surface)
    record = record_mod.read(root, opened.pack.id)
    require_upgradable(record.entry, opened.pack)
    plan = plan_mod.build_plan(root, opened, resolutions, record=record)
    install.require_confirmed(plan, plan_id)
    return install.execute(root, opened, plan, record, run_class=_UpgradeRun)


def require_upgradable(entry: record_mod.PackRecord | None, pack: Pack) -> None:
    """The refusals of design D9: the pack is installed, its install is finished, and the source is a higher version."""
    if entry is None:
        raise PackError("PACK_NOT_INSTALLED", f"{pack.id} is not installed in this vault, so there is nothing to upgrade.",
                        f"Call {plan_mod.PREVIEW_CALL} with this source, then pack.install with its plan_id.", pack=pack.id)
    if entry.state == record_mod.INSTALLING or entry.switch_pending == "install":
        raise PackError("PACK_INSTALL_UNFINISHED", f"the install of {pack.id} {entry.version} is unfinished, so it cannot be upgraded yet.",
                        f"Finish it with pack.install and the source of {entry.version}.{WAY_OUT}", installed=entry.version, source=pack.version)
    if entry.state == record_mod.UPGRADING or entry.switch_pending == plan_mod.UPGRADE_MODE:
        if pack.version != entry.version:
            raise PackError("PACK_UPGRADE_UNFINISHED", f"an upgrade of {pack.id} to {entry.version} is unfinished, and this source is {pack.version}.",
                            f"Finish it with pack.upgrade and the source of {entry.version}.{WAY_OUT}", target=entry.version, source=pack.version)
        return
    if not is_higher(pack.version, entry.version):
        raise PackError("PACK_VERSION_NOT_HIGHER", f"the vault holds {pack.id} {entry.version}, and this source is {pack.version}, which is not higher.",
                        f"Use a source of a version higher than {entry.version}. "
                        + ("The pack is not complete, so only a higher version completes it." if entry.dropped else f"pack.install resolves the held parts of {entry.version}."),
                        installed=entry.version, source=pack.version)


# --- the three-way comparison of one part ----------------------------------------------------------------------------


class Assessment:
    """The current hash and the resulting three-way decision for one part."""

    __slots__ = ("current", "decision")

    def __init__(self, decision: str, current: str | None) -> None:
        self.decision, self.current = decision, current


def assess(root: Path, entry: record_mod.PackRecord, landed: record_mod.PartRecord, part: Part, bindings: apply.Bindings,
           kept: dict[str, Pack | None], inventory: collisions.Inventory, page: str | None, *,
           skill_hashes: dict[str, str | None] | None = None) -> Assessment:
    """Compare the part's base, its page or collection now, and the new version's text, each resolved with the record's bindings."""
    new = _hashes(root, part, bindings)
    mapped_part = landed.disposition == record_mod.MAPPED
    if mapped_part:
        current = None
    elif skill_hashes is not None and landed.id in skill_hashes:
        current = skill_hashes[landed.id]
    else:
        current = _current(root, landed, inventory, page)
    return Assessment(compare.decide(_bases(root, entry, landed, bindings, kept, current), current, new, mapped=mapped_part), current)


def _hashes(root: Path, part: Part, bindings: apply.Bindings) -> frozenset[str]:
    """The canonical hashes that a part's text can have once stored: a skill page has two spellings, a manifest one."""
    if part.kind == KIND_SKILL:
        return frozenset(build.skill_hashes(root, part, bindings.links, read_only=True))
    return frozenset({build.collection_hash(part, bindings.identities, bindings.methods, bindings.links)})


def _bases(root: Path, entry: record_mod.PackRecord, landed: record_mod.PartRecord, bindings: apply.Bindings,
           kept: dict[str, Pack | None], current: str | None) -> frozenset[str]:
    """The recorded base, and the base version's own text from its kept source: two spellings of one text count as one."""
    found = {landed.base_hash} if landed.base_hash else set()
    base = _kept_pack(root, entry, landed.base_version, kept)
    part = base.find(landed.id) if base is not None else None
    if part is not None and part.kind == landed.kind:
        # A collection has one canonical spelling. Its recorded base still names the previous method path.
        if part.kind == KIND_SKILL or not found:
            found |= _hashes(root, part, apply.base_bindings(landed, bindings))
        if part.kind == KIND_SKILL and landed.base_skill_paths and current not in found:
            # A governed move can rewrite an inbound link without editing the dependent skill's own text.
            moved = _hashes(root, part, bindings)
            if current in moved:
                found |= moved
    return frozenset(found)


def _kept_pack(root: Path, entry: record_mod.PackRecord, version: str | None, kept: dict[str, Pack | None]) -> Pack | None:
    if version is None:
        return None
    if version not in kept:
        try:
            kept[version] = read_kept_version(root, entry, version)
        except PackError:
            # Without the kept source the recorded base hash alone decides, which holds a part rather than overwrite it.
            kept[version] = None
    return kept[version]


def _current(root: Path, landed: record_mod.PartRecord, inventory: collisions.Inventory, page: str | None) -> str | None:
    """The canonical hash of the user's part now; None when the user deleted it."""
    try:
        if landed.kind == KIND_SKILL:
            path, digest = _skill_location(root, landed)
            return digest if path == page else UNREADABLE
        _manifest, source = inventory.resolve(str(landed.target), recorded_page=page)
        return canonical.collection(*build.page_parts(source))
    except (OpError, CollectionError) as error:
        raise_if_busy(error)
        return None if error.code == "COLLECTION_NOT_FOUND" else UNREADABLE
    except (ValueError, OSError, vault.VaultPathError):
        return UNREADABLE


def _skill_location(root: Path, landed: record_mod.PartRecord) -> tuple[str | None, str | None]:
    try:
        found = switch.find_skill(root, landed)
        if found is not None:
            path, text, _guard = found
            return path, canonical.skill(*build.page_parts(text))
    except (PackError, vault.FrontmatterError):
        return landed.target, UNREADABLE
    return landed.target, None


def _skill_locations(root: Path, entry: record_mod.PackRecord, pack: Pack) -> tuple[record_mod.PackRecord, dict[str, str | None]]:
    """Use each verified location for the plan's observed target and its method and prose bindings."""
    parts = dict(entry.parts)
    hashes: dict[str, str | None] = {}
    for part in pack.parts:
        landed = parts.get(part.id)
        if (part.kind != KIND_SKILL or landed is None or landed.kind != KIND_SKILL or not landed.in_pack
                or landed.disposition != record_mod.CREATED):
            continue
        path, hashes[part.id] = _skill_location(root, landed)
        if path != landed.target:
            parts[part.id] = replace(landed, target=path)
    return replace(entry, parts=parts), hashes


# --- the plan --------------------------------------------------------------------------------------------------------


def build_plan(root: Path, opened: OpenedSource, resolved: dict[str, tuple[str, Any]], entry: record_mod.PackRecord) -> Plan:
    """Plan the move of the installed pack to the opened version, or show the recorded plan of an unfinished upgrade."""
    pack = opened.pack
    require_upgradable(entry, pack)
    if entry.state == record_mod.UPGRADING:
        return plan_mod.recorded_plan(root, pack, entry, resolved, plan_mod.UPGRADE_MODE)
    plan = Plan(pack, plan_mod.UPGRADE_MODE, resolved)
    plan.strategy = automatic_collection.create_storage(root)
    plan.record_extra = {"from_version": entry.version, "from_state": entry.state}
    entry, skill_hashes = _skill_locations(root, entry, pack)
    bindings = apply.bindings_from_record(root, pack, entry)
    plan.identities.update(bindings.identities)
    plan.methods.update(bindings.methods)
    inventory = collisions.Inventory(root)
    skills = collisions.live_skill_names(root, [plan_mod.skill_name(part) for part in pack.parts
                                               if part.kind == KIND_SKILL])
    plan.observed["skill_names_checked"] = skills.checked
    kept: dict[str, Pack | None] = {}
    pages = entry.part_pages()
    for part in pack.parts:
        landed = entry.parts.get(part.id)
        if landed is None or not landed.in_pack:
            plan.parts.append(plan_mod.plan_new_part(root, plan, part, resolved.get(part.id), inventory, skills))
        else:
            plan.parts.append(_plan_existing(root, plan, entry, landed, part, resolved.get(part.id), bindings, kept, pages, inventory,
                                             skill_hashes))
    for landed in entry.parts.values():
        if landed.in_pack and pack.find(landed.id) is None:
            plan.parts.append(PartPlan(landed.id, landed.kind, GONE, landed.target, pages.get(landed.id),
                                       {"note": f"{pack.version} no longer carries it, so it stays in your vault as your own"}))
    _hold_dependent_skills(plan, entry)
    plan_mod.assign_symbols(plan)
    # The record's own bindings win: an existing part keeps the identity and page it landed on.
    plan.identities.update(bindings.identities)
    plan.methods.update(bindings.methods)
    plan.links.update(bindings.links)
    plan_mod.check_needs(plan)
    plan_mod.validate_collections(root, plan)
    plan_mod.validate_skills(root, plan, skills)
    plan.notes.append("A collection change applies only where the collection accepts it with the rows it holds now; any other change is held for your review. "
                      "A skill that links a held collection is held with it.")
    plan.notes.append("New skills start off. Collection changes pause managed skills until the upgrade finishes and collection holds clear.")
    plan_mod.digest(root, plan)
    return plan


def _plan_existing(root: Path, plan: Plan, entry: record_mod.PackRecord, landed: record_mod.PartRecord, part: Part,
                   resolution: tuple[str, Any] | None, bindings: apply.Bindings, kept: dict[str, Pack | None],
                   pages: dict[str, str], inventory: collisions.Inventory, skill_hashes: dict[str, str | None]) -> PartPlan:
    """What the upgrade does with a part that the vault holds already."""
    if landed.kind != part.kind:
        raise PackError("PACK_PART_KIND_CHANGED", f"{part.id!r} changed from {landed.kind} to {part.kind}.",
                        "Give the new kind a different part id, then preview again.", part=part.id)
    if resolution is not None and resolution[0] in plan_mod.COLLISION_VERBS:
        raise PackError("PACK_RESOLUTION_INVALID", f"{resolution[0]} resolves a collision, and {part.id!r} is already installed.",
                        "Resolve a held part with take_pack, keep_mine or accept_differences.", part=part.id)
    page = landed.target if landed.kind == KIND_SKILL else pages.get(part.id) or build.manifest_page(part)
    if part.kind == KIND_VOCABULARY or landed.kind == KIND_VOCABULARY:
        return _plan_vocabulary(root, plan, landed, part, resolution)
    if landed.disposition == record_mod.SKIPPED:
        _refuse_resolution(landed, resolution, "it was skipped when the pack was installed")
        return PartPlan(part.id, part.kind, SKIP_ACTION, None, page, {"note": "you skipped it when the pack was installed, and it stays skipped"})
    if resolution is not None and skill_hashes.get(part.id) != UNREADABLE:
        return _plan_resolution(root, plan, landed, part, resolution, page, inventory)
    found = assess(root, entry, landed, part, bindings, kept, inventory, page, skill_hashes=skill_hashes)
    if landed.disposition == record_mod.MAPPED and part.kind == KIND_COLLECTION:
        # A mapping's decision depends only on the pack. Its displayed differences and confirmation share one snapshot.
        try:
            manifest, text = inventory.resolve(str(landed.target), recorded_page=page)
            page = manifest.path
            plan.mapped_fronts[part.id] = build.page_parts(text)[0]
            found.current = vault.content_hash(text)
        except (OpError, CollectionError) as error:
            raise_if_busy(error)
            found.current = None if error.code == "COLLECTION_NOT_FOUND" else UNREADABLE
        except (ValueError, OSError, vault.VaultPathError):
            found.current = UNREADABLE
    if found.current == UNREADABLE:
        fix = f"Check {page}. If the {landed.kind} moved, let the serving vault index its new path, then preview again."
        plan.needs.append({
            "part": part.id,
            "problem": f"the current contents of {part.id!r} could not be verified",
            "fix": fix,
        })
    # The source digest binds proposed bytes. Warming the resolver can add an equivalent spelling
    # without changing the displayed action, so only the action and current target belong here.
    plan.observed[part.id] = {"decision": found.decision, "current": found.current, "target": landed.target, "page": page}
    return PartPlan(part.id, part.kind, found.decision, landed.target, page, _decision_detail(landed, part, found))


def dependency_hold(part_id: str, collections: list[str]) -> tuple[str, str]:
    """The reason and note of a skill held for the collections it links, as the preview and the run both say them."""
    return compare.COLLECTION_HELD, (f"it links {', '.join(collections)}, which stays held, so its new text is not written; "
                                     f"resolve {', '.join(collections)}, then take the pack's version of {part_id}")


def _hold_dependent_skills(plan: Plan, entry: record_mod.PackRecord) -> None:
    """Show a skill as held when a collection it links stays held, as the run will hold it."""
    def stays_held(item: PartPlan) -> bool:
        landed = entry.parts.get(item.id)
        # A mapped collection with blocking differences stays held until its owner resolves it, whatever the new version says.
        persistent = landed is not None and (landed.held or {}).get("reason") == switch.BLOCKING
        return item.kind == KIND_COLLECTION and item.action not in (RESOLVE, GONE) and (item.action == compare.HOLD or persistent)

    kept = [item.id for item in plan.parts if stays_held(item)]
    for item in plan.parts:
        if item.kind != KIND_SKILL or item.action != compare.APPLY:
            continue
        blockers = [key for key in plan.pack.part(item.id).depends_on if key in kept]
        if blockers:
            reason, note = dependency_hold(item.id, blockers)
            item.action, item.detail = compare.HOLD, {"reason": reason, "note": note}
            plan.observed[item.id]["decision"] = compare.HOLD


def _refuse_resolution(landed: record_mod.PartRecord, resolution: tuple[str, Any] | None, why: str) -> None:
    if resolution is not None:
        raise PackError("PACK_RESOLUTION_INVALID", f"{resolution[0]} resolves a held part, and {landed.id!r} is not held: {why}.",
                        f"Remove {landed.id!r} from the resolutions.", part=landed.id)


def _plan_resolution(root: Path, plan: Plan, landed: record_mod.PartRecord, part: Part, resolution: tuple[str, Any],
                     page: str | None, inventory: collisions.Inventory) -> PartPlan:
    """A held part with the user's resolution: the resolution replaces the comparison, and applies against the new version."""
    verb = resolution[0]
    if landed.held is None:
        raise PackError("PACK_RESOLUTION_INVALID", f"{part.id!r} is not held, so {verb} has nothing to resolve.",
                        f"Remove {part.id!r} from the resolutions.", part=part.id)
    return PartPlan(part.id, part.kind, RESOLVE, landed.target, page,
                    plan_mod.resolution_detail(root, plan, part, landed, verb, inventory, page))


def _decision_detail(landed: record_mod.PartRecord, part: Part, found: Assessment) -> dict[str, Any]:
    detail: dict[str, Any] = {}
    if found.decision == compare.APPLY:
        detail["note"] = ("edited in place; its identity, created time and status stay" if part.kind == KIND_SKILL
                          else "revised where the collection accepts the new manifest with the rows it holds, otherwise held for your review")
    elif found.decision == compare.HOLD:
        reason, note = hold_reason(landed, found.current)
        detail.update(reason=reason, note=note)
    elif found.decision == compare.REBASE:
        detail["note"] = "already the pack's new text, so it becomes the new base"
    elif found.decision == compare.LEAVE_DELETED:
        detail["note"] = "you deleted it and the pack did not change it, so it stays deleted"
    return detail


def hold_reason(landed: record_mod.PartRecord, current: str | None) -> tuple[str, str]:
    """Why a part is held after the comparison, as the record and the review item name it."""
    if landed.disposition == record_mod.MAPPED:
        return compare.MAPPED_CHANGED, "the pack changed this part, and your mapped part is never changed by the pack"
    if current == UNREADABLE:
        return compare.REVISE_REFUSED, "the current contents could not be verified; the part stays as it is"
    if current is None:
        return compare.DELETED, "you deleted this part, and the pack changed it"
    return compare.EDITED, "you changed this part, and the pack changed it too"


def _plan_vocabulary(root: Path, plan: Plan, landed: record_mod.PartRecord, part: Part, resolution: tuple[str, Any] | None) -> PartPlan:
    """Only a new declaration can add a missing key. Missing older keys stay deleted."""
    _refuse_resolution(landed, resolution, "a vocabulary part is never held")
    if landed.disposition == record_mod.SKIPPED:
        return PartPlan(part.id, part.kind, SKIP_ACTION, None, None, {"note": "you skipped it when the pack was installed, and it stays skipped"})
    state = vocab.classify(root, part, previous=set(landed.declared_keys))
    plan.observed[part.id] = {"adds": sorted(state.adds), "collides": sorted(state.collides), "deleted": sorted(state.deleted)}
    detail = {"registry": state.registry, "adds": sorted(state.adds), "present": sorted(state.present), "collides": sorted(state.collides)}
    if state.deleted:
        detail["left_deleted"] = sorted(state.deleted)
    if state.collides:
        detail["note"] = "the vault holds a different entry for these keys, and an upgrade keeps the vault's entry"
    return PartPlan(part.id, part.kind, compare.APPLY if state.adds else PRESENT, state.registry, None, detail)


def preview_outcome(plan: Plan) -> str:
    """The sentence that opens an upgrade preview, from the plan alone."""
    pack = plan.pack
    counts: dict[str, int] = {}
    for item in plan.parts:
        counts[item.action] = counts.get(item.action, 0) + 1
    start = plan.record_extra.get("from_version")
    head = (f"Upgrading {pack.title} from {start} to {pack.version}" if start else f"Finishing the upgrade of {pack.title} to {pack.version}")
    changed = counts.get(compare.APPLY, 0) + counts.get(CREATE, 0) + counts.get(RESOLVE, 0)
    return (f"{head} would change {changed} part(s), leave {counts.get(compare.KEEP, 0) + counts.get(compare.REBASE, 0)} as they are, "
            f"and hold {counts.get(compare.HOLD, 0)} for your review.")


# --- the run ---------------------------------------------------------------------------------------------------------


class _UpgradeRun(install._Run):
    """One upgrade in progress. It reuses install's record writes and its steps for a part that is new in this version."""

    STATE, NOUN, CALL = record_mod.UPGRADING, "Upgrade", "pack.upgrade"
    KEEPS_RECORDED_PARTS = True

    def __init__(self, root: Path, plan: Plan, opened: OpenedSource) -> None:
        super().__init__(root, plan, opened)
        self.kept: dict[str, Pack | None] = {}

    def begin(self, record: record_mod.Record) -> None:
        super().begin(record)
        if any(item.kind == KIND_COLLECTION and item.action not in (compare.KEEP, SKIP_ACTION, GONE) for item in self.plan.parts):
            switch.apply(self.root, self.record, None, enabled=False, pack_id=self.pack.id,
                         retained={part.id for part in self.pack.parts}, why=install.why_of(self.plan, "pause skills during collection changes"))
        # A plan read back from the record knows only its new parts' symbols; the parts that landed before bind through the record.
        bound = apply.bindings_from_record(self.root, self.pack, self.entry)
        self.plan.identities.update(bound.identities)
        self.plan.methods.update(bound.methods)
        self.plan.links.update(bound.links)

    def _starting_identities(self) -> dict[str, str]:
        return {key: value.target for key, value in self.entry.parts.items()
                if value.in_pack and value.kind == KIND_COLLECTION and value.target and value.disposition != record_mod.SKIPPED}

    # -- vocabulary (step 3): keys that this version adds to a part that landed before --

    def vocabulary(self) -> None:
        super().vocabulary()
        for item in self.plan.parts:
            landed = self.entry.parts.get(item.id)
            if (item.id in self.entry.completed or item.kind != KIND_VOCABULARY or landed is None
                    or landed.disposition != record_mod.CREATED or item.action not in (compare.APPLY, PRESENT)):
                continue
            part = self.pack.part(item.id)
            declared = sorted(part.entries)
            if item.action == PRESENT and declared == landed.declared_keys:
                continue
            state, keys = self.apply_vocabulary(part, item, install.why_of(self.plan, f"upgrade {part.id}"))
            landed.declared_keys = declared
            # The prior source still documents the last keys written when only the declarations changed.
            if keys:
                landed.keys.update(keys)
                landed.base_hash, landed.base_version = canonical.vocabulary(landed.keys), self.pack.version
            self.entry.completed[part.id] = f"added {len(state.adds)} key(s)"
            self.land(landed)

    # -- the parts that landed before (step 6): each decided again against the vault as it is now --

    def existing(self) -> None:
        pack = self.pack
        # A held collection holds the skills that link it, so each skill is decided after every collection it links.
        for item in sorted(self.plan.parts, key=lambda planned: planned.kind == KIND_SKILL):
            if item.id in self.entry.completed or item.action in (CREATE, MAP_ACTION, SKIP_ACTION):
                continue
            landed = self.entry.parts.get(item.id)
            if landed is None or not landed.in_pack:
                continue
            checkpoint()
            if landed.kind == KIND_VOCABULARY:
                continue
            elif item.action == RESOLVE:
                said = held.resolve_part(self.root, pack, self.record, landed, self.plan.resolutions[item.id][0], item.detail,
                                         page=item.page, why=install.why_of(self.plan, "upgrade"))
            else:
                said = self._reconcile(landed, pack.part(item.id))
            self.entry.completed[item.id] = said
            self.land(landed)

    def _reconcile(self, landed: record_mod.PartRecord, part: Part) -> str:
        bindings = apply.bindings_from_record(self.root, self.pack, self.entry)
        found = assess(self.root, self.entry, landed, part, bindings, self.kept,
                       collisions.Inventory(self.root), self.plan.part(landed.id).page)
        what, why = found.decision, install.why_of(self.plan, f"upgrade {part.id}")
        blockers = [key for key in part.depends_on if self._is_held_collection(key)] if what == compare.APPLY and landed.kind == KIND_SKILL else []
        if blockers:
            reason, note = dependency_hold(part.id, blockers)
            landed.held = {"reason": reason, "note": note, "differences": [], "blocking": [], "proposed": {}}
            return f"held: {note}"
        if what == compare.APPLY and self.plan.part(landed.id).action != compare.APPLY:
            # Only a part that the owner saw as an apply is written. One that decides apply now changed after the preview.
            landed.held = {"reason": compare.REVISE_REFUSED, "differences": [], "blocking": [], "proposed": {},
                           "note": "the part changed after the preview, so its new text was not written; preview the upgrade again to review it"}
            return f"held: {landed.held['note']}"
        if what == compare.APPLY:
            try:
                refused = self._apply(landed, part, bindings, why, found.current)
            except PackError as error:
                # The page writer refuses a skill edit that a create accepts, so a refusal holds the part; it must not strand the upgrade.
                landed.held = {"reason": compare.REVISE_REFUSED, "differences": [], "blocking": [], "proposed": {},
                               "note": f"the page writer refused the new text of {part.id}: {error.reason}"}
                return f"held: {landed.held['note']}"
            if refused is not None:
                reason = compare.NEEDS_NEW_COLLECTION if refused.needs_new_collection else compare.REVISE_REFUSED
                landed.held = {"reason": reason, "note": held.refused_note(landed.id, refused), "differences": [], "blocking": [], "proposed": {}}
                return f"held: {landed.held['note']}"
            what = "updated"
        elif what == compare.REBASE:
            landed.base_hash, landed.base_version = found.current, self.pack.version
        elif what == compare.HOLD:
            reason, note = hold_reason(landed, found.current)
            landed.held = {"reason": reason, "note": note, "differences": [], "blocking": [], "proposed": {}}
            return f"held: {note}"
        elif what == compare.KEEP:
            landed.base_version = self.pack.version
        if what != compare.LEAVE_DELETED:
            apply.bind_base(landed, part, self.entry)
        if what != compare.LEAVE_DELETED and landed.kind == KIND_SKILL and landed.disposition == record_mod.CREATED:
            # The status that the pack's file declares may change between versions without the text changing.
            landed.declared_status = build.declared_status(part)
            landed.skill_base_fields = build.skill_fields(part)
        if landed.held is not None and landed.held.get("reason") != switch.BLOCKING:
            landed.held = None
        return what

    def _is_held_collection(self, part_id: str) -> bool:
        landed = self.entry.parts.get(part_id)
        return landed is not None and landed.in_pack and landed.kind == KIND_COLLECTION and landed.held is not None

    def _apply(self, landed: record_mod.PartRecord, part: Part, bindings: apply.Bindings, why: str,
               expected_content: str | None) -> apply.Refused | None:
        if landed.kind == KIND_SKILL:
            landed.base_hash = apply.edit_skill(self.root, landed, part, bindings, why=why,
                                                expected_content=expected_content)
        else:
            result = apply.revise_collection(self.root, str(landed.target), part, bindings, page=self.plan.part(part.id).page,
                                             step=f"pack:{self.pack.id}:{part.id}", why=why, expected_content=expected_content)
            if isinstance(result, apply.Refused):
                return result
            landed.base_hash = result
        landed.base_version = self.pack.version
        return None

    # -- the last step (7) --

    def finish(self) -> None:
        self.existing()
        new = [item for item in self.plan.parts if item.action in (CREATE, MAP_ACTION)]
        self.settle_bases(new)
        # The pack returns to the state that it had before, so a disabled pack stays disabled through its upgrade.
        before = self.plan.record_extra.get("from_state")
        self.close(record_mod.DISABLED if before == record_mod.DISABLED else record_mod.INSTALLED, "upgrade")

    def result(self) -> dict[str, Any]:
        pack, summary = self.pack, self.summary
        before = self.plan.record_extra.get("from_version")
        held_ids = sorted(landed.id for landed in self.entry.parts.values() if landed.held is not None and landed.in_pack)
        outcome = f"Upgraded {pack.title} from {before} to {pack.version}."
        if held_ids:
            outcome += f" Held for your review: {', '.join(held_ids)}."
        if summary.get("held"):
            outcome += f" Managed skills stay off until you resolve {', '.join(summary['held'])}."
        elif self.entry.state == record_mod.DISABLED:
            outcome += " The pack is still disabled."
        outcome += switch.exceptions(summary)
        return {"outcome": outcome, "held": held_ids,
                "parts": [{"part": item.id, "kind": item.kind, "disposition": item.disposition, "target": item.target}
                          for item in self.entry.parts.values()],
                "diagnostics": {"plan_id": self.entry.plan_id, "state": self.entry.state, "source": self.entry.source,
                                "from_version": before, "did": self.did, "switch": summary}}
