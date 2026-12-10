"""Upgrade (design D9, D10; tasks 5.1 to 5.3): move an installed pack to a higher version, part by part, never over the user's own.

Each part that the vault holds is compared three ways (``compare.decide``). The plan shows the decision without reading a
row, so a preview stays as cheap as an install's. The run decides again with the vault as it is then, so a part that an
interrupted run already moved is kept, and a collection change applies only when the guarded revise's own dry run accepts it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import automatic_collection, vault
from ..cli_ops import OpError
from ..structured_collections import CollectionError
from . import apply, build, canonical, collisions, compare, held, install, switch, vocab
from . import plan as plan_mod
from . import record as record_mod
from .errors import PackError
from .format import KIND_COLLECTION, KIND_SKILL, KIND_VOCABULARY, Pack, Part, is_higher, read_zip
from .plan import CREATE, MAP_ACTION, PRESENT, RESOLVE, SKIP_ACTION, PartPlan, Plan
from .source import REMOTE, OpenedSource, open_source

#: What the plan says about a part that this version of the pack no longer carries.
GONE = "gone"
#: A page that cannot be read as a skill is no spelling of any pack text, so a comparison holds it.
UNREADABLE = "unreadable"


def upgrade(root: Path, source: object, resolutions: object = None, plan_id: str | None = None, *, surface: str = REMOTE) -> dict[str, Any]:
    """Apply the confirmed upgrade plan for ``source``, or finish the recorded one."""
    root = Path(root)
    opened = open_source(root, source, surface=surface)
    record = record_mod.read(root)
    require_upgradable(record.pack(opened.pack.id), opened.pack)
    plan = plan_mod.build_plan(root, opened, resolutions)
    install.require_confirmed(plan, plan_id)
    return install.execute(root, opened, plan, record, run_class=_UpgradeRun)


def require_upgradable(entry: record_mod.PackRecord | None, pack: Pack) -> None:
    """The refusals of design D9: the pack is installed, its install is finished, and the source is a higher version."""
    if entry is None:
        raise PackError("PACK_NOT_INSTALLED", f"{pack.id} is not installed in this vault, so there is nothing to upgrade.",
                        f"Call {plan_mod.PREVIEW_CALL} with this source, then pack.install with its plan_id.", pack=pack.id)
    if entry.state == record_mod.INSTALLING:
        raise PackError("PACK_INSTALL_UNFINISHED", f"the install of {pack.id} {entry.version} is unfinished, so it cannot be upgraded yet.",
                        f"Finish it with pack.install and the source of {entry.version}.", installed=entry.version, source=pack.version)
    if entry.state == record_mod.UPGRADING:
        if pack.version != entry.version:
            raise PackError("PACK_UPGRADE_UNFINISHED", f"an upgrade of {pack.id} to {entry.version} is unfinished, and this source is {pack.version}.",
                            f"Finish it with pack.upgrade and the source of {entry.version}.", target=entry.version, source=pack.version)
        return
    if not is_higher(pack.version, entry.version):
        raise PackError("PACK_VERSION_NOT_HIGHER", f"the vault holds {pack.id} {entry.version}, and this source is {pack.version}, which is not higher.",
                        f"Use a source of a version higher than {entry.version}. pack.install resolves the held parts of {entry.version}.",
                        installed=entry.version, source=pack.version)


# --- the three-way comparison of one part ----------------------------------------------------------------------------


class Assessment:
    """B, C and N of one part as canonical hashes, and the row of the design's table that they give."""

    __slots__ = ("current", "decision", "new")

    def __init__(self, decision: str, current: str | None, new: frozenset[str]) -> None:
        self.decision, self.current, self.new = decision, current, new


def assess(root: Path, pack: Pack, entry: record_mod.PackRecord, landed: record_mod.PartRecord, part: Part, bindings: apply.Bindings,
           kept: dict[str, Pack | None]) -> Assessment:
    """Compare the part's base, its page or collection now, and the new version's text, each resolved with the record's bindings."""
    new = _hashes(root, part, bindings)
    mapped_part = landed.disposition == record_mod.MAPPED
    current = None if mapped_part else _current(root, landed)
    return Assessment(compare.decide(_bases(root, pack, landed, bindings, kept), current, new, mapped=mapped_part), current, new)


def _hashes(root: Path, part: Part, bindings: apply.Bindings) -> frozenset[str]:
    """The canonical hashes that a part's text can have once stored: a skill page has two spellings, a manifest one."""
    if part.kind == KIND_SKILL:
        return frozenset(build.skill_hashes(root, part, bindings.links))
    return frozenset({build.collection_hash(part, bindings.identities, bindings.methods, bindings.links)})


def _bases(root: Path, pack: Pack, landed: record_mod.PartRecord, bindings: apply.Bindings, kept: dict[str, Pack | None]) -> frozenset[str]:
    """The recorded base, and the base version's own text from its kept source: two spellings of one text count as one."""
    found = {landed.base_hash} if landed.base_hash else set()
    base = _kept_pack(root, pack.id, landed.base_version, kept)
    part = base.find(landed.id) if base is not None else None
    if part is not None and part.kind == landed.kind:
        found |= _hashes(root, part, bindings)
    return frozenset(found)


def _kept_pack(root: Path, pack_id: str, version: str | None, kept: dict[str, Pack | None]) -> Pack | None:
    if version is None:
        return None
    if version not in kept:
        try:
            kept[version] = read_zip(vault.read_guarded_bytes(root, root / record_mod.source_rel(pack_id, version))[0])
        except (OSError, PackError, vault.VaultPathError):
            # Without the kept source the recorded base hash alone decides, which holds a part rather than overwrite it.
            kept[version] = None
    return kept[version]


def _current(root: Path, landed: record_mod.PartRecord) -> str | None:
    """The canonical hash of the user's part now; None when the user deleted it."""
    if not apply.exists(root, landed):
        return None
    try:
        if landed.kind == KIND_SKILL:
            return canonical.skill(*build.page_parts(vault.read_guarded_text(root, root / str(landed.target))[0]))
        return apply.stored_collection_hash(root, str(landed.target))
    except (ValueError, OSError, OpError, CollectionError):
        return UNREADABLE


# --- the plan --------------------------------------------------------------------------------------------------------


def build_plan(root: Path, opened: OpenedSource, resolved: dict[str, tuple[str, Any]], entry: record_mod.PackRecord) -> Plan:
    """Plan the move of the installed pack to the opened version, or show the recorded plan of an unfinished upgrade."""
    pack = opened.pack
    require_upgradable(entry, pack)
    if entry.state == record_mod.UPGRADING:
        return _recorded(pack, entry, resolved)
    plan = Plan(pack, plan_mod.UPGRADE_MODE, resolved)
    plan.strategy = automatic_collection.create_storage(root)
    plan.record_extra = {"from_version": entry.version, "from_state": entry.state}
    bindings = apply.bindings_from_record(root, pack, entry)
    inventory = collisions.inventory(root)
    skills = collisions.live_skill_names(root)
    plan.observed["skill_names_checked"] = skills.checked
    kept: dict[str, Pack | None] = {}
    pages = _recorded_pages(entry)
    for part in pack.parts:
        landed = entry.parts.get(part.id)
        if landed is None:
            plan.parts.append(plan_mod.plan_new_part(root, plan, part, resolved.get(part.id), inventory, skills))
        else:
            plan.parts.append(_plan_existing(root, plan, entry, landed, part, resolved.get(part.id), bindings, kept, pages))
    for landed in entry.parts.values():
        if landed.in_pack and pack.find(landed.id) is None:
            plan.parts.append(PartPlan(landed.id, landed.kind, GONE, landed.target, pages.get(landed.id),
                                       {"note": f"{pack.version} no longer carries it, so it stays in your vault as your own"}))
    plan.identities.update(bindings.identities)
    plan.methods.update(bindings.methods)
    plan_mod.assign_symbols(plan)
    # The record's own bindings win: an existing part keeps the identity and page it landed on.
    plan.identities.update(bindings.identities)
    plan.methods.update(bindings.methods)
    plan.links.update(bindings.links)
    plan_mod.check_needs(plan)
    plan_mod.validate_collections(root, plan)
    plan.notes.append("A collection change applies only where the collection accepts it with the rows it holds now; any other change is held for your review.")
    plan.notes.append("New skills of this pack arrive switched off, and the closing step applies the one switch rule.")
    plan_mod.digest(root, plan)
    return plan


def _recorded_pages(entry: record_mod.PackRecord) -> dict[str, str]:
    return {item["id"]: item["page"] for item in entry.plan.get("parts", []) if item.get("page")}


def _recorded(pack: Pack, entry: record_mod.PackRecord, resolved: dict[str, tuple[str, Any]]) -> Plan:
    """The plan that an interrupted upgrade recorded before it wrote anything, which the run resumes."""
    recorded = {key: next(iter(value.items())) for key, value in entry.plan.get("resolutions", {}).items()}
    if entry.plan.get("source_digest") != pack.digest:
        raise PackError("PACK_SOURCE_CHANGED", "this source is not the one that the unfinished upgrade recorded.",
                        f"Pass the source of {pack.id} {entry.version} that started the upgrade.")
    if resolved and resolved != recorded:
        raise PackError("PACK_PLAN_CHANGED", "these resolutions differ from the recorded plan of the unfinished upgrade.",
                        "Leave the resolutions out to resume the recorded plan.")
    plan = install.plan_from_record(pack, entry, plan_mod.UPGRADE_MODE)
    plan.record_extra = {key: entry.plan[key] for key in ("from_version", "from_state") if key in entry.plan}
    plan.notes.append(f"An upgrade of {pack.id} to {pack.version} is unfinished; this call resumes it after the parts that already landed.")
    return plan


def _plan_existing(root: Path, plan: Plan, entry: record_mod.PackRecord, landed: record_mod.PartRecord, part: Part,
                   resolution: tuple[str, Any] | None, bindings: apply.Bindings, kept: dict[str, Pack | None], pages: dict[str, str]) -> PartPlan:
    """What the upgrade does with a part that the vault holds already."""
    if resolution is not None and resolution[0] in plan_mod.COLLISION_VERBS:
        raise PackError("PACK_RESOLUTION_INVALID", f"{resolution[0]} resolves a collision, and {part.id!r} is already installed.",
                        "Resolve a held part with take_pack, keep_mine or accept_differences.", part=part.id)
    page = landed.target if landed.kind == KIND_SKILL else pages.get(part.id) or build.manifest_page(part)
    if part.kind == KIND_VOCABULARY or landed.kind == KIND_VOCABULARY:
        return _plan_vocabulary(root, plan, landed, part, resolution)
    if landed.disposition == record_mod.SKIPPED:
        _refuse_resolution(landed, resolution, "it was skipped when the pack was installed")
        return PartPlan(part.id, part.kind, SKIP_ACTION, None, page, {"note": "you skipped it when the pack was installed, and it stays skipped"})
    if resolution is not None:
        return _plan_resolution(root, plan, landed, part, resolution, page)
    found = assess(root, plan.pack, entry, landed, part, bindings, kept)
    plan.observed[part.id] = {"decision": found.decision, "current": found.current, "new": sorted(found.new)}
    return PartPlan(part.id, part.kind, found.decision, landed.target, page, _decision_detail(landed, part, found))


def _refuse_resolution(landed: record_mod.PartRecord, resolution: tuple[str, Any] | None, why: str) -> None:
    if resolution is not None:
        raise PackError("PACK_RESOLUTION_INVALID", f"{resolution[0]} resolves a held part, and {landed.id!r} is not held: {why}.",
                        f"Remove {landed.id!r} from the resolutions.", part=landed.id)


def _plan_resolution(root: Path, plan: Plan, landed: record_mod.PartRecord, part: Part, resolution: tuple[str, Any], page: str | None) -> PartPlan:
    """A held part with the user's resolution: the resolution replaces the comparison, and applies against the new version."""
    verb = resolution[0]
    if landed.held is None:
        raise PackError("PACK_RESOLUTION_INVALID", f"{part.id!r} is not held, so {verb} has nothing to resolve.",
                        f"Remove {part.id!r} from the resolutions.", part=part.id)
    apply.require_resolvable(root, landed, verb, plan_mod.TAKE_PACK)
    detail: dict[str, Any] = {"resolution": verb, "held": landed.held}
    if verb == plan_mod.ACCEPT:
        accepted = plan_mod.blocking_keys(root, part, landed)
        if landed.disposition != record_mod.MAPPED or not accepted:
            raise PackError("PACK_RESOLUTION_INVALID", f"accept_differences applies only to a mapped collection held for blocking differences, which {part.id!r} is not.",
                            "Use take_pack or keep_mine for it.", part=part.id)
        detail["accepted"] = accepted
    if verb == plan_mod.TAKE_PACK and part.kind == KIND_SKILL and landed.disposition == record_mod.CREATED:
        detail.update(name=plan_mod.skill_name(part), text=part.text)
    plan.observed[part.id] = {"resolution": verb, "held": True}
    return PartPlan(part.id, part.kind, RESOLVE, landed.target, page, detail)


def _decision_detail(landed: record_mod.PartRecord, part: Part, found: Assessment) -> dict[str, Any]:
    detail: dict[str, Any] = {}
    if found.decision == compare.APPLY:
        detail["note"] = ("edited in place; its identity, created time and status stay" if part.kind == KIND_SKILL
                          else "revised where the collection accepts the new manifest with the rows it holds, otherwise held for your review")
        if part.kind == KIND_SKILL:
            # The text is what the skill will tell an agent to do, so the preview shows it for the user to read.
            detail.update(name=plan_mod.skill_name(part), text=part.text)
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
    if current is None:
        return compare.DELETED, "you deleted this part, and the pack changed it"
    return compare.EDITED, "you changed this part, and the pack changed it too"


def _plan_vocabulary(root: Path, plan: Plan, landed: record_mod.PartRecord, part: Part, resolution: tuple[str, Any] | None) -> PartPlan:
    """A vocabulary part only adds keys, so an upgrade adds the keys that the new version carries and the vault lacks."""
    _refuse_resolution(landed, resolution, "a vocabulary part is never held")
    if landed.disposition == record_mod.SKIPPED:
        return PartPlan(part.id, part.kind, SKIP_ACTION, None, None, {"note": "you skipped it when the pack was installed, and it stays skipped"})
    state = vocab.classify(root, part)
    plan.observed[part.id] = {"adds": sorted(state.adds), "collides": sorted(state.collides)}
    detail = {"registry": state.registry, "adds": sorted(state.adds), "present": sorted(state.present), "collides": sorted(state.collides)}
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
        self.did: list[dict[str, str]] = []
        self.kept: dict[str, Pack | None] = {}

    def begin(self, record: record_mod.Record) -> None:
        super().begin(record)
        # A plan read back from the record knows only its new parts' symbols; the parts that landed before bind through the record.
        bound = apply.bindings_from_record(self.root, self.pack, self.entry)
        self.plan.identities.update(bound.identities)
        self.plan.methods.update(bound.methods)
        self.plan.links.update(bound.links)

    def _starting_identities(self) -> dict[str, str]:
        return {key: value.target for key, value in self.entry.parts.items()
                if value.kind == KIND_COLLECTION and value.target and value.disposition != record_mod.SKIPPED}

    # -- vocabulary (step 3): keys that this version adds to a part that landed before --

    def vocabulary(self) -> None:
        super().vocabulary()
        for item in self.plan.parts:
            landed = self.entry.parts.get(item.id)
            if item.kind != KIND_VOCABULARY or landed is None or landed.disposition != record_mod.CREATED or item.action != compare.APPLY:
                continue
            part = self.pack.part(item.id)
            state = vocab.classify(self.root, part)
            vocab.apply(self.root, part, state, why=install.why_of(self.plan, f"upgrade {part.id}"))
            landed.keys.update(vocab.entry_hashes(self.root, part, sorted(state.adds)))
            landed.base_hash, landed.base_version = canonical.vocabulary(landed.keys), self.pack.version
            self.land(landed)
            self.did.append({"part": part.id, "did": f"added {len(state.adds)} key(s)"})

    # -- the parts that landed before (step 6): each decided again against the vault as it is now --

    def existing(self) -> None:
        pack = self.pack
        for item in self.plan.parts:
            landed = self.entry.parts.get(item.id)
            part = pack.find(item.id)
            if item.action == GONE and landed is not None:
                landed.in_pack, landed.held = False, None
                self.land(landed)
                self.did.append({"part": landed.id, "did": "left in place as your own"})
                continue
            if (landed is None or part is None or part.kind == KIND_VOCABULARY or landed.disposition == record_mod.SKIPPED
                    or not landed.in_pack):
                continue
            if item.action == RESOLVE:
                said = held.resolve_part(self.root, pack, self.entry, landed, self.plan.resolutions[item.id][0], item.detail.get("accepted"),
                                         why=install.why_of(self.plan, "upgrade"))
                self.did.append({"part": landed.id, "did": said})
            else:
                self._reconcile(landed, part)
            self.land(landed)

    def _reconcile(self, landed: record_mod.PartRecord, part: Part) -> None:
        bindings = apply.bindings_from_record(self.root, self.pack, self.entry)
        found = assess(self.root, self.pack, self.entry, landed, part, bindings, self.kept)
        what, why = found.decision, install.why_of(self.plan, f"upgrade {part.id}")
        if what == compare.APPLY:
            refused = self._apply(landed, part, bindings, why)
            if refused is not None:
                reason = compare.NEEDS_NEW_COLLECTION if refused.needs_new_collection else compare.REVISE_REFUSED
                landed.held = {"reason": reason, "note": held.refused_note(landed.id, refused), "differences": [], "blocking": [], "proposed": {}}
                self.did.append({"part": landed.id, "did": f"held: {landed.held['note']}"})
                return
            what = "updated"
        elif what == compare.REBASE:
            landed.base_hash, landed.base_version = found.current, self.pack.version
        elif what == compare.HOLD:
            reason, note = hold_reason(landed, found.current)
            landed.held = {"reason": reason, "note": note, "differences": [], "blocking": [], "proposed": {}}
            self.did.append({"part": landed.id, "did": f"held: {note}"})
            return
        elif what == compare.KEEP:
            landed.base_version = self.pack.version
        if what != compare.LEAVE_DELETED and landed.kind == KIND_SKILL and landed.disposition == record_mod.CREATED:
            # The status that the pack's file declares may change between versions without the text changing.
            landed.declared_status = build.declared_status(part)
        if landed.held is not None and landed.held.get("reason") != switch.BLOCKING:
            landed.held = None
        if what != compare.KEEP:
            self.did.append({"part": landed.id, "did": what})

    def _apply(self, landed: record_mod.PartRecord, part: Part, bindings: apply.Bindings, why: str) -> apply.Refused | None:
        if landed.kind == KIND_SKILL:
            landed.base_hash = apply.edit_skill(self.root, str(landed.target), part, bindings, why=why)
        else:
            refused = apply.revise_collection(self.root, str(landed.target), part, bindings, step=f"pack:{self.pack.id}:{part.id}", why=why)
            if refused is not None:
                return refused
            landed.base_hash = apply.stored_collection_hash(self.root, str(landed.target))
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
        outcome = f"Upgraded {pack.title} from {before} to {pack.version}: {len([d for d in self.did if not d['did'].startswith('held')])} part(s) changed"
        if held_ids:
            outcome += f", and {', '.join(held_ids)} held for your review"
        if summary.get("held"):
            outcome += f"; the pack's skills stay off until {', '.join(summary['held'])} is resolved."
        elif self.entry.state == record_mod.DISABLED:
            outcome += "; the pack is still disabled, so its skills stay off."
        else:
            outcome += "; the pack's skills are on."
        return {"outcome": outcome, "held": held_ids,
                "parts": [{"part": item.id, "kind": item.kind, "disposition": item.disposition, "target": item.target}
                          for item in self.entry.parts.values()],
                "diagnostics": {"plan_id": self.entry.plan_id, "state": self.entry.state, "source": self.entry.source,
                                "from_version": before, "did": self.did, "switch": summary}}
