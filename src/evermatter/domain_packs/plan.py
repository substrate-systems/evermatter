"""The plan of a pack operation, and the preview that shows it (design D3, D5, D6; tasks 2.2 to 2.4).

``build`` reads the pack and the vault and writes nothing. Install calls it again and compares the ``plan_id``, so a
vault that changed after preview is refused. The plan is a digest over the source, the resolutions and the observed
state of every target, and exists only for a plan with no open collision and no failed precondition.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import (
    automatic_collection,
    create_file,
    memory_refs,
    record_memory,
    records,
    relation_registry,
    semantic_writes,
    structured_collections,
    vault,
    vault_skills,
)
from ..cli_ops import OpError
from ..collection_profiles import RECORDS_PROFILE
from ..collection_store import admission, reference_declarations
from ..structured_collections import CollectionError, parse_manifest_bytes
from . import apply, build, canonical, collisions, mapped, switch, symbols, vocab, yaml_text
from . import record as record_mod
from .errors import WAY_OUT, PackError, raise_if_busy
from .format import KIND_COLLECTION, KIND_SKILL, KIND_VOCABULARY, Pack, Part
from .record import APPLY, CREATE, GONE, MAP_ACTION, PRESENT, RESOLVE, SKIP_ACTION
from .source import OpenedSource

# The resolution verbs of design D13: the operation's own contract fixes them, and code implements each one.
MAP, SKIP, TAKE_PACK, KEEP_MINE, ACCEPT = "map", "skip", "take_pack", "keep_mine", "accept_differences"
VERBS = (MAP, SKIP, TAKE_PACK, KEEP_MINE, ACCEPT)  # nosemgrep: ep-word-set -- the closed resolution verbs of the pack operations.
COLLISION_VERBS = (MAP, SKIP)  # nosemgrep: ep-word-set -- the two verbs that resolve a collision.
HOLD_VERBS = (TAKE_PACK, KEEP_MINE, ACCEPT)  # nosemgrep: ep-word-set -- the verbs that resolve a held part.

#: A preview-only action. A confirmed plan cannot contain a collision.
COLLISION = "collision"

PREVIEW_CALL = "pack.preview"
#: A plan's mode when the vault holds the pack at a lower version: install writes a fresh pack, upgrade moves one on.
UPGRADE_MODE = "upgrade"
RESUME_MODE = "resume"
_RECORDED_DETAILS = ("adds", "accepted", "before_hash", "optional_fields")


@dataclass(slots=True)
class PartPlan:
    id: str
    kind: str
    action: str
    #: A collection identity, a skill's vault path, or a registry name; None while the part is a collision or skipped.
    target: str | None = None
    #: The page the part would land on (a collection's manifest, a skill's page).
    page: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    already_landed: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"part": self.id, "kind": self.kind, "action": PRESENT if self.already_landed else self.action,
                "target": self.target, "path": self.page, **self.detail}


@dataclass(slots=True)
class Plan:
    pack: Pack
    mode: str
    resolutions: dict[str, tuple[str, Any]]
    parts: list[PartPlan] = field(default_factory=list)
    preconditions: list[dict[str, Any]] = field(default_factory=list)
    #: What completes the plan: an open collision or a skipped part that another part needs.
    needs: list[dict[str, Any]] = field(default_factory=list)
    strategy: str = ""
    #: The identity each part has now: a mapped or landed part's own, and a placeholder for a part install will create.
    identities: dict[str, str] = field(default_factory=dict)
    methods: dict[str, str] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)
    observed: dict[str, Any] = field(default_factory=dict)
    #: Defer the comparison until all targets, including later mappings, have bindings.
    mapped_fronts: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    plan_id: str | None = None
    observed_digest: str = ""
    #: What an operation adds to the recorded plan beyond the shared form, such as upgrade's starting version and state.
    record_extra: dict[str, Any] = field(default_factory=dict)

    def part(self, part_id: str) -> PartPlan:
        return next(item for item in self.parts if item.id == part_id)

    @property
    def complete(self) -> bool:
        return not self.needs and not self.preconditions

    def record_form(self) -> dict[str, Any]:
        """What install records before it writes a part, enough to resume without a new preview."""
        parts = [{"id": item.id, "kind": item.kind, "action": item.action, "target": item.target, "page": item.page,
                  **{key: item.detail[key] for key in _RECORDED_DETAILS if key in item.detail}}
                 for item in self.parts]
        _check_recorded_parts(self.pack, parts, self.mode, self.resolutions)
        return {
            "source_digest": self.pack.digest,
            "mode": self.mode,
            "observed_digest": self.observed_digest,
            "resolutions": {key: {verb: value} for key, (verb, value) in self.resolutions.items()},
            "strategy": self.strategy,
            "parts": parts,
            **self.record_extra,
        }


# --- resolutions -----------------------------------------------------------------------------------------------------


def normalise(pack: Pack, resolutions: object) -> dict[str, tuple[str, Any]]:
    """The request's resolutions as ``{part id: (verb, value)}``, refusing a shape or a part that does not exist."""
    if resolutions in (None, {}):
        return {}
    if not isinstance(resolutions, Mapping):
        raise PackError("PACK_RESOLUTION_INVALID", "resolutions must map a part id to one resolution.",
                        "Pass resolutions such as {books: {map: <collection identity>}, reading: {skip: true}}.")
    known = {part.id for part in pack.parts}
    found: dict[str, tuple[str, Any]] = {}
    for part_id, resolution in resolutions.items():
        if part_id not in known:
            raise PackError("PACK_RESOLUTION_INVALID", f"resolutions name {part_id!r}, which is no part of {pack.id}.",
                            f"Use one of the part ids: {', '.join(sorted(known))}.", part=str(part_id))
        if not isinstance(resolution, Mapping) or len(resolution) != 1 or next(iter(resolution)) not in VERBS:
            raise PackError("PACK_RESOLUTION_INVALID", f"the resolution of {part_id!r} must hold exactly one of {', '.join(VERBS)}.",
                            f"Write it as {{{MAP}: <identity or path>}} or {{{SKIP}: true}}.", part=part_id)
        verb, value = next(iter(resolution.items()))
        if verb == MAP and not (isinstance(value, str) and value.strip()):
            raise PackError("PACK_RESOLUTION_INVALID", f"map for {part_id!r} must name an existing collection identity or skill path.",
                            "Pass the identity or path as text.", part=part_id)
        if verb != MAP and value is not True:
            raise PackError("PACK_RESOLUTION_INVALID", f"{verb} for {part_id!r} must be true.", f"Write {{{verb}: true}}.", part=part_id)
        found[part_id] = (verb, value.strip() if isinstance(value, str) else value)
    return found


# --- the plan --------------------------------------------------------------------------------------------------------


def build_plan(root: Path, opened: OpenedSource, resolutions: object, *, record: record_mod.Record | None = None) -> Plan:
    """Plan the install of the opened pack, or the resolution of its held parts, against the vault as it is now."""
    root = Path(root)
    pack = opened.pack
    resolved = normalise(pack, resolutions)
    if record is None:
        record = record_mod.read(root, pack.id)
    held = record.entry
    if held is not None and held.switch_pending in (record_mod.DISABLE_ACTION, record_mod.ENABLE_ACTION):
        raise PackError("PACK_NOT_SETTLED", f"{held.id} still needs to finish switching its skills.",
                        f"Run pack.{held.switch_pending} for {held.id}, then preview again.", pack=held.id)
    if held is not None and held.dropped is not None and held.version == pack.version:
        raise PackError("PACK_DROPPED", f"the {held.dropped} of {held.id} {held.version} was dropped, so the pack is not complete.",
                        f"Fix the source, raise its version above {held.version}, preview and run pack.upgrade, then call pack.enable.", pack=held.id)
    if held is not None and (held.state == record_mod.INSTALLING or held.switch_pending == "install"):
        mode = "resolve" if held.plan.get("mode") == "resolve" else RESUME_MODE
        return recorded_plan(root, pack, held, resolved, mode)
    if held is not None and held.switch_pending == UPGRADE_MODE:
        return recorded_plan(root, pack, held, resolved, UPGRADE_MODE)
    if held is not None and (held.version != pack.version or held.state == record_mod.UPGRADING):
        from . import upgrade

        return upgrade.build_plan(root, opened, resolved, held)
    plan = Plan(pack, "resolve" if held is not None else "fresh", resolved)
    if held is not None:
        _plan_held(root, plan, held, resolved)
        validate_skills(root, plan)
    else:
        if any(part.kind == KIND_COLLECTION for part in pack.parts):
            plan.strategy = automatic_collection.create_storage(root)
        _plan_parts(root, plan, resolved)
    digest(root, plan)
    return plan


def recorded_plan(root: Path, pack: Pack, entry: record_mod.PackRecord, resolved: dict[str, tuple[str, Any]], mode: str) -> Plan:
    """Reissue the original plan of an interrupted write after verifying its source and resolutions."""
    action = "upgrade" if mode == UPGRADE_MODE else "install"
    if entry.version != pack.version or entry.plan.get("source_digest") != pack.digest:
        raise PackError("PACK_SOURCE_CHANGED", f"this source differs from the one that started the unfinished {action}.",
                        f"Pass the original source of {entry.id} {entry.version}.{WAY_OUT}")
    try:
        recorded = normalise(pack, entry.plan["resolutions"])
    except PackError as error:
        raise record_mod.unreadable() from error
    _check_recorded_parts(pack, entry.plan["parts"], mode, recorded)
    if resolved and resolved != recorded:
        raise PackError("PACK_PLAN_CHANGED", f"these resolutions differ from the recorded {action} plan.",
                        "Leave the resolutions out to resume the recorded plan.")
    plan = Plan(pack, mode, recorded, strategy=entry.plan["strategy"], plan_id=entry.plan_id)
    plan.record_extra = {key: entry.plan[key] for key in ("from_version", "from_state") if key in entry.plan}
    for raw in entry.plan["parts"]:
        detail = {key: raw[key] for key in _RECORDED_DETAILS if key in raw}
        if raw["action"] == RESOLVE:
            detail["resolution"] = recorded[raw["id"]][0]
        landed = entry.parts.get(raw["id"])
        already_landed = raw["action"] == CREATE and landed is not None and landed.disposition == record_mod.CREATED
        if already_landed and not entry.switch_pending and landed.kind != KIND_VOCABULARY:
            if not _matches_landed(root, landed, raw["page"]):
                plan.needs.append({
                    "part": landed.id,
                    "problem": f"the previously landed {landed.id!r} part is missing or changed at {raw['page']}",
                    "fix": f"Restore {raw['page']} to the version the pack wrote, then preview again.",
                })
                already_landed = False
        plan.parts.append(PartPlan(raw["id"], raw["kind"], raw["action"], landed.target if already_landed else raw["target"],
                                   raw["page"], detail, already_landed=already_landed))
    assign_symbols(plan)
    for item in plan.parts:
        if "optional_fields" in item.detail:  # after assign_symbols: show the definitions resolved, as the write takes them
            front = build.resolved_front(pack.part(item.id), plan.identities, plan.methods, plan.links)
            item.detail["proposed"] = mapped._plain(mapped.confirmed_fields(front, item.detail["optional_fields"]))
    if plan.needs:
        plan.plan_id = None
    plan.notes.append(f"An {action} of {pack.id} {pack.version} is unfinished. The original plan continues after the parts that landed.")
    return plan


def _check_recorded_parts(pack: Pack, parts: list[dict[str, Any]], mode: str,
                          resolutions: Mapping[str, tuple[str, Any]]) -> None:
    """Require one runnable disposition for every source part before publishing or resuming a plan."""
    remaining = {part.id: part for part in pack.parts}
    upgrade = mode == UPGRADE_MODE
    actions = record_mod.UPGRADE_PART_ACTIONS if upgrade else record_mod.INSTALL_PART_ACTIONS
    for part in parts:
        action, expected = part["action"], remaining.pop(part["id"], None)
        if expected is None and upgrade and action == GONE:
            continue
        if expected is None or part["kind"] != expected.kind:
            raise record_mod.unreadable()
        if mode == "resolve":
            if action not in (PRESENT, SKIP_ACTION, RESOLVE) or (action == RESOLVE) != (resolutions.get(expected.id, (None,))[0] in HOLD_VERBS):
                raise record_mod.unreadable()
            continue
        if action not in actions or action == GONE or (action == PRESENT and expected.kind != KIND_VOCABULARY):
            raise record_mod.unreadable()
        verb, target = resolutions.get(part["id"], (None, None))
        if (action == RESOLVE and verb not in HOLD_VERBS) or (action == MAP_ACTION and verb != MAP):
            raise record_mod.unreadable()
        if action == SKIP_ACTION and not upgrade and verb != SKIP:
            raise record_mod.unreadable()
        if action == MAP_ACTION and expected.kind == KIND_SKILL:
            if (part["page"], part["target"]) != (build.skill_page(expected), build.managed_page(target)):
                raise record_mod.unreadable()
        if action == CREATE:
            if expected.kind == KIND_SKILL:
                page = build.skill_page(expected)
                destination = (page, page)
            elif expected.kind == KIND_COLLECTION:
                destination = (build.manifest_page(expected), None)
            else:
                destination = (None, expected.registry)
            if (part["page"], part["target"]) != destination:
                raise record_mod.unreadable()
    if remaining:
        raise record_mod.unreadable()


def _matches_landed(root: Path, landed: record_mod.PartRecord, page: str) -> bool:
    if landed.kind == KIND_SKILL:
        text = page_text(root, page)
        try:
            return (text is not None and memory_refs.identity_from_markdown(text) == landed.skill_identity
                    and canonical.skill(*build.page_parts(text)) == landed.base_hash)
        except vault.FrontmatterError:
            return False
    try:
        manifest, text = record_memory.collection_manifest(root, page)
    except (CollectionError, OpError) as error:
        raise_if_busy(error)
        return False
    return manifest.collection_id == landed.target and canonical.collection(*build.page_parts(text)) in (
        landed.base_hash, landed.closing_hash,
    )


def _plan_parts(root: Path, plan: Plan, resolved: dict[str, tuple[str, Any]]) -> None:
    pack = plan.pack
    for part_id, (verb, _value) in resolved.items():
        if verb in HOLD_VERBS:
            raise PackError("PACK_RESOLUTION_INVALID", f"{verb} resolves a held part, and {part_id!r} is held by no installed pack.",
                            f"Remove {part_id!r} from the resolutions, or use map or skip for a collision.", part=part_id)
    inventory = collisions.Inventory(root)
    skills = collisions.live_skill_names(root, [skill_name(part) for part in pack.parts if part.kind == KIND_SKILL])
    plan.observed["skill_names_checked"] = skills.checked
    for part in pack.parts:
        plan.parts.append(plan_new_part(root, plan, part, resolved.get(part.id), inventory, skills))
    assign_symbols(plan)
    check_needs(plan)
    validate_collections(root, plan)
    validate_skills(root, plan)
    plan.notes.append("New skills stay off until install finishes and no collection blocks them. You control any mapped skills.")


def plan_new_part(root: Path, plan: Plan, part: Part, resolution: tuple[str, Any] | None, inventory: collisions.Inventory,
                  skills: collisions.SkillNames) -> PartPlan:
    """What installing a part that the vault holds no record of does, by its kind, with the collision rules of D7."""
    if part.kind == KIND_VOCABULARY:
        return _plan_vocabulary(root, plan, part, resolution)
    if part.kind == KIND_SKILL:
        return _plan_skill(root, plan, part, resolution, skills)
    return _plan_collection(root, plan, part, resolution, inventory)


def _collision(plan: Plan, part: Part, page: str, why: str, existing: Mapping[str, Any], verbs: tuple[str, ...],
               extra: Mapping[str, Any] | None = None) -> PartPlan:
    options = " or ".join(f"{{{verb}: ...}}" for verb in verbs)
    plan.needs.append({"part": part.id, "problem": f"{part.id!r} collides: {why}.",
                       "fix": f"Resolve {part.id!r} with {options} in the resolutions, then preview again."})
    return PartPlan(part.id, part.kind, COLLISION, None, page,
                    {**(extra or {}), "collision": {"why": why, "existing": dict(existing), "resolutions": list(verbs)}})


def _creatable(root: Path, plan: Plan, part: Part, page: str, detail: dict[str, Any]) -> PartPlan:
    try:
        vault.PathGuard.capture(root, page, leaf_policy="absent")
    except vault.PathGuardError as error:
        return _collision(plan, part, page, error.reason, {"path": page}, COLLISION_VERBS, detail)
    # The page writer files a new skill page under the spelling of a folder that looks the same (`Skills/_tra-sh` lands in an
    # existing `Skills/_trash`), and install then cannot find the page where the plan put it. A collection's create keeps its spelling.
    landing = vault.respell_new_path(root, page) if part.kind == KIND_SKILL else page
    if landing != page:
        return _collision(plan, part, page, f"the vault would file a new page at {page} as {landing}, because a folder with a look-alike name exists",
                          {"path": landing}, COLLISION_VERBS, detail)
    plan.observed[part.id] = {"page": page, "absent": True}
    return PartPlan(part.id, part.kind, CREATE, page if part.kind == KIND_SKILL else None, page, detail)


def skill_name(part: Part) -> str:
    skill = vault_skills.recognise(build.skill_page(part), part.frontmatter)
    return skill.name if skill is not None else ""


def _plan_skill(root: Path, plan: Plan, part: Part, resolution: tuple[str, Any] | None, skills: collisions.SkillNames) -> PartPlan:
    page = build.skill_page(part)
    detail = {"name": skill_name(part)}
    if resolution is not None and resolution[0] == SKIP:
        return PartPlan(part.id, part.kind, SKIP_ACTION, None, page, detail)
    if resolution is not None and resolution[0] == MAP:
        target = build.managed_page(resolution[1])
        text = page_text(root, target)
        front = yaml_text.frontmatter(text, strict=False)[0] if text is not None else {}
        if text is None or vault_skills.recognise(target, front) is None:
            raise PackError("PACK_MAP_TARGET_INVALID", f"{resolution[1]} is no skill page in the vault, so {part.id!r} cannot map onto it.",
                            "Map onto the path of a SKILL.md page with a name and a description, or skip the part.", part=part.id)
        plan.observed[part.id] = {"mapped": target, "sha256": hashlib.sha256(text.encode()).hexdigest()}
        return PartPlan(part.id, part.kind, MAP_ACTION, target, page, detail)
    if resolution is not None:
        raise _verb_refused(part, resolution[0], COLLISION_VERBS)
    existing = page_text(root, page)
    if existing is not None or (root / page).exists():
        plan.observed[part.id] = {"page": page, "sha256": vault.content_hash(existing) if existing is not None else None}
        return _collision(plan, part, page, f"a page already exists at {page}", {"path": page}, COLLISION_VERBS)
    clash = skills.paths(skill_name(part))
    if clash:
        plan.observed[part.id] = {"page": page, "clash": sorted(clash)}
        return _collision(plan, part, page, f"a live skill named {skill_name(part)!r} exists at {clash[0]}", {"path": clash[0]}, COLLISION_VERBS)
    if not skills.checked:
        detail["name_check"] = "the catalogue could not complete its name check"
    return _creatable(root, plan, part, page, detail)


def page_text(root: Path, page: str) -> str | None:
    path = root / page
    if not path.is_file():
        return None
    try:
        return vault.read_guarded_text(root, path)[0]
    except (OSError, UnicodeError, vault.VaultPathError, vault.PathGuardError):
        return None


def _plan_collection(root: Path, plan: Plan, part: Part, resolution: tuple[str, Any] | None, inventory: collisions.Inventory) -> PartPlan:
    page = build.manifest_page(part)
    matches, complete = inventory.titled(str(part.frontmatter.get("title", "")))
    detail: dict[str, Any] = {"possible_matches": matches, "possible_matches_complete": complete}
    if resolution is not None and resolution[0] == SKIP:
        return PartPlan(part.id, part.kind, SKIP_ACTION, None, page, detail)
    if resolution is not None and resolution[0] == MAP:
        manifest, text = _mapped_manifest(inventory, part, resolution[1])
        plan.mapped_fronts[part.id] = _current_front(text)
        plan.observed[part.id] = {"mapped": manifest.collection_id, "sha256": hashlib.sha256(text.encode()).hexdigest()}
        detail.update(possible_matches=[m for m in matches if m["collection_id"] != manifest.collection_id])
        return PartPlan(part.id, part.kind, MAP_ACTION, manifest.collection_id, manifest.path, detail)
    if resolution is not None:
        raise _verb_refused(part, resolution[0], COLLISION_VERBS)
    existing = inventory.at_path(page)
    if existing is not None or (root / page).exists():
        plan.observed[part.id] = {"page": page, "collection": (existing or {}).get("collection_id")}
        return _collision(plan, part, page, f"a collection already exists at {page}", existing or {"path": page}, COLLISION_VERBS, detail)
    return _creatable(root, plan, part, page, detail)


def _current_front(text: str) -> Mapping[str, Any]:
    return yaml_text.frontmatter(text, strict=False)[0]


def _mapped_manifest(inventory: collisions.Inventory, part: Part, reference: str):
    try:
        return inventory.resolve(reference)
    except (CollectionError, OpError) as error:
        raise_if_busy(error)
        raise PackError("PACK_MAP_TARGET_INVALID", f"preview could not verify {reference} as a collection for {part.id!r}.",
                        "Map using the existing collection's manifest path, or skip the part.", part=part.id) from error


def _verb_refused(part: Part, verb: str, allowed: tuple[str, ...]) -> PackError:
    return PackError("PACK_RESOLUTION_INVALID", f"{verb} does not apply to {part.id!r} here.",
                     f"Use {' or '.join(allowed)} for it.", part=part.id)


def _plan_vocabulary(root: Path, plan: Plan, part: Part, resolution: tuple[str, Any] | None) -> PartPlan:
    if resolution is not None and resolution[0] not in (SKIP,):
        raise PackError("PACK_RESOLUTION_INVALID", f"{resolution[0]} does not apply to the vocabulary part {part.id!r}.",
                        "A vocabulary part resolves only with {skip: true}, which keeps the vault's own entry.", part=part.id)
    state = vocab.classify(root, part, skipped=resolution is not None)
    plan.observed[part.id] = {"adds": sorted(state.adds), "present": sorted(state.present), "collides": sorted(state.collides)}
    detail = {"registry": state.registry, "adds": sorted(state.adds), "present": sorted(state.present), "collides": sorted(state.collides)}
    if state.collides and resolution is None:
        plan.needs.append({"part": part.id, "problem": f"the vault holds a different entry for {', '.join(sorted(state.collides))} in {state.registry}.",
                           "fix": f"Resolve {part.id!r} with {{skip: true}}, which keeps the vault's entries, then preview again."})
        return PartPlan(part.id, part.kind, COLLISION, state.registry, None, {**detail, "collision": {"resolutions": [SKIP]}})
    if resolution is not None:
        return PartPlan(part.id, part.kind, SKIP_ACTION, None, None, detail)
    return PartPlan(part.id, part.kind, CREATE if state.adds else PRESENT, state.registry, None, detail)


# --- symbols, needs and validation -----------------------------------------------------------------------------------


def assign_symbols(plan: Plan) -> None:
    """The identity, method and link text that each landing or mapped part gives a symbol."""
    for item in plan.parts:
        if item.kind == KIND_COLLECTION:
            if item.action in (MAP_ACTION, PRESENT) and item.target:
                plan.identities[item.id] = item.target
            elif item.action == CREATE:
                plan.identities[item.id] = build.placeholder_identity(plan.pack.id, item.id)
            if item.page and item.action != SKIP_ACTION:
                plan.links[item.id] = build.link_target(item.page)
        elif item.kind == KIND_SKILL and item.action in (CREATE, MAP_ACTION, PRESENT):  # nosemgrep: ep-word-membership -- these plan actions each supply a skill path.
            page = item.target or item.page
            plan.methods[item.id] = f"[[{build.link_target(str(page))}]]"
            plan.links[item.id] = build.link_target(str(page))


def check_needs(plan: Plan) -> None:
    """A skipped or open part that another part's symbol needs leaves the plan incomplete, naming the dependent part."""
    by_id = {item.id: item for item in plan.parts}
    for part_id, current in plan.mapped_fronts.items():
        front = build.resolved_front(plan.pack.part(part_id), plan.identities, plan.methods, plan.links)
        by_id[part_id].detail["differences"] = [item.as_dict() for item in mapped.differences(front, current)]
    for part in plan.pack.parts:
        for target in part.depends_on:
            other = by_id[target]
            if other.action == SKIP_ACTION:
                plan.needs.append({"part": part.id, "problem": f"{part.id!r} needs {target!r}, which the request skips.",
                                   "fix": f"Map {target!r} onto an existing part, or stop skipping it, then preview again."})


def _parsed(root: Path, plan: Plan, part: Part, *, strategy: str):
    """The manifest as create would parse it, with the plan's identities in view."""
    leave_out = frozenset()  # a cycle's closing references are valid at preview: every target is a pack part
    text = build.collection_text(root, part, identity=build.placeholder_identity(plan.pack.id, part.id),
                                 identities=plan.identities, methods=plan.methods, links=plan.links,
                                 leave_out=leave_out, strategy=strategy)
    yaml_text.require_rendered_shape(text, where=part.file, code="PACK_PART_INVALID", part=part.id)
    return parse_manifest_bytes(root, build.manifest_page(part), text.encode("utf-8"))


def validate_skills(root: Path, plan: Plan, live: collisions.SkillNames | None = None) -> None:
    """Check planned skill names together and run the native creation checks on new pages."""
    names: dict[str, str] = {}
    for item in plan.parts:
        if item.kind != KIND_SKILL or not (item.action in (CREATE, APPLY) or plan.resolutions.get(item.id, (None,))[0] == TAKE_PACK):
            continue
        name = skill_name(plan.pack.part(item.id))
        if name in names:
            plan.needs.append({"part": item.id, "problem": f"two skills have the name {name!r}",
                               "fix": f"Give {names[name]} and {item.id} different skill names, then preview again."})
        names[name] = item.id
        front, body = build.skill_content(plan.pack.part(item.id), plan.links, status=None)
        block = vault.serialize_frontmatter(front)
        yaml_text.require_rendered_shape(f"{block}\n{body}", where=plan.pack.part(item.id).file,
                                         code="PACK_PART_INVALID", part=item.id)
        # The page writer keeps some lists as text, such as tags, and a date in any list. Reject that loss before any write.
        stored = vault.yaml_safe_load(block)
        for key, value in front.items():
            if key not in stored or canonical.encoded(stored[key]) != canonical.encoded(value):
                raise PackError("PACK_PART_INVALID", f"The page writer cannot preserve field {key!r} of skill {item.id!r}.",
                                "Write the items of this list as text, or put the typed values in a mapping.", part=item.id, key=key)
        if item.action != CREATE:
            if live is None:
                live = collisions.live_skill_names(root, [skill_name(part) for part in plan.pack.parts if part.kind == KIND_SKILL])
            conflict = next((path for path in live.paths(name) if path != item.target), None)
            if conflict:
                plan.needs.append({"part": item.id, "problem": f"a live skill named {name!r} exists at {conflict}",
                                   "fix": "Give the skills different names, then preview again."})
            elif not live.checked:
                item.detail["name_check"] = "the catalogue could not complete its name check"
            continue
        try:
            preflight = create_file.create_file(root, path=str(item.page), content=body, frontmatter=front, validate_only=True,
                                                _assign_identity=build.new_identity())
            # A dry run returns the blocking findings that the commit raises, so raise them here or install refuses what preview approved.
            semantic_writes.require_committable(preflight)
        except create_file.CreateFileError as error:
            raise refused_skill(item.id, error) from error
        except semantic_writes.SemanticWriteError as error:
            raise refused_skill(item.id, create_file.CreateFileError(error.code, error.reason)) from error


def refused_skill(part_id: str, error: create_file.CreateFileError) -> PackError:
    """The pack error for a skill page that the page writer refuses, naming the part and what the writer says to change."""
    return PackError("PACK_SKILL_REFUSED", f"the part {part_id!r} is refused as a skill page: {error.reason}",
                     "Correct the skill part's frontmatter or text, or the access rule over its path, then preview again.", part=part_id)


def validate_collections(root: Path, plan: Plan) -> None:
    relations = _relations_view(root, plan)
    parsed: dict[str, Any] = {}
    destinations = [(item.page, item.id) for item in plan.parts if item.action == CREATE and item.page]
    inventory = collisions.Inventory(root)
    # A part that needs a skipped or colliding part has no identity to resolve yet; the plan already says what completes it.
    open_parts = {item.id for item in plan.parts if item.action in (SKIP_ACTION, COLLISION)}
    for item in plan.parts:
        if item.kind != KIND_COLLECTION or item.action not in (CREATE, PRESENT, MAP_ACTION):
            continue
        part = plan.pack.part(item.id)
        if open_parts.intersection(part.depends_on):
            continue
        try:
            manifest = _parsed(root, plan, part, strategy=plan.strategy)
            refusal = records.store_only_refusal(manifest) if plan.strategy != "sqlite" else None
            if refusal is not None:
                _store_precondition(plan, part, refusal)
                manifest = _parsed(root, plan, part, strategy="sqlite")
            records.require_valid_manifest(root, manifest, relations=relations)
            if manifest.semantic_profile != RECORDS_PROFILE.name:
                raise CollectionError("RECORDS_PROFILE_REQUIRED", f"a pack collection is a {RECORDS_PROFILE.name} collection, and this one is {manifest.semantic_profile}")
            if item.action == CREATE:
                # Create's own path checks (a path a moved page still claims, a case variant, an existing source), so install refuses nothing more.
                records.require_creatable_collection(root, root / build.manifest_page(part), manifest)
                destinations.append((manifest.storage.source, part.id))
        except CollectionError as error:
            raise PackError(error.code, f"the part {part.id!r} is refused as a collection: {error.reason}.",
                            "Correct the part's manifest so that it passes, then preview again.", part=part.id,
                            **{key: value for key, value in error.details.items() if key in ("field", "expected", "example", "received")}) from error  # nosemgrep: ep-word-membership -- these named keys are collection validation diagnostics.
        # References target the owner's actual mapped schema, not the pack's candidate.
        if item.action != MAP_ACTION:
            parsed[part.id] = manifest
    _check_destinations(destinations)
    for item in plan.parts:
        if item.kind != KIND_COLLECTION or item.action not in (CREATE, PRESENT):
            continue
        part = plan.pack.part(item.id)
        if open_parts.intersection(part.depends_on):
            continue
        for location, value in symbols.reference_values(part.frontmatter):
            target_id = symbols.part_id_of(str(value))
            target = parsed.get(target_id)
            if target is None:
                item_target = plan.part(target_id)
                if item_target.target is not None:
                    try:
                        target = inventory.resolve(item_target.target, recorded_page=item_target.page)[0]
                    except (CollectionError, OpError) as error:
                        raise_if_busy(error)
                        raise PackError(error.code, f"The reference target {target_id!r} of {part.id!r} could not be verified.",
                                        "Restore the referenced collection or remove the reference, then preview again.",
                                        part=part.id, target=target_id) from error
                    parsed[target_id] = target
            if target is not None:
                declaration = next(item for item in structured_collections.declared_references(parsed[part.id].schema)
                                   if f"{item.location}.references.collection" == location)
                try:
                    reference_declarations.require_target_shape(
                        target, declaration, derived=bool(target.derived), field=location)
                except CollectionError as error:
                    raise PackError(error.code, f"the part {part.id!r} references {target_id!r}, which cannot be a reference target: {error.reason}.",
                                    f"Map every natural-key field of {target_id!r} in the reference's key, change that natural key to one string, date or datetime field, or remove the reference.",
                                    part=part.id, target=target_id) from error


def _check_destinations(destinations: list[tuple[str, str]]) -> None:
    """A planned page or storage folder must still be absent after the other parts land."""
    paths = sorted((structured_collections._portable_path_key(path).split("/"), part) for path, part in destinations)
    for (parent, first), (child, second) in zip(paths, paths[1:], strict=False):
        if child[:len(parent)] == parent:
            raise PackError("CREATE_ONLY_CONFLICT", f"Parts {first!r} and {second!r} overlap at {'/'.join(parent)}.",
                            "Give each part a separate path outside the other part's pages and storage, then preview again.",
                            part=second, target=first)


def _relations_view(root: Path, plan: Plan) -> Any:
    """Each save must fit on its own and the combined additions must fit the current overlay."""
    groups: dict[str, list[PartPlan]] = {}
    for item in plan.parts:
        if item.kind == KIND_VOCABULARY and item.target and item.detail.get("adds"):
            groups.setdefault(item.target, []).append(item)
    relations = None
    for name, items in groups.items():
        additions = {key: plan.pack.part(item.id).entries[key] for item in items for key in item.detail["adds"]}
        if len(items) > 1:
            vocab.validate_additions(root, plan.pack.part(items[-1].id), additions)
        if name == relation_registry.SPEC.name:
            relations = vocab.proposed_view(root, relation_registry.SPEC, additions)
    return relations


def _store_precondition(plan: Plan, part: Part, refusal: CollectionError) -> None:
    """A store-only feature on a vault with no store: report the store admission's own refusal for it."""
    if any(item["part"] == part.id for item in plan.preconditions):
        return
    admitted = admission.enrollment_required()
    plan.preconditions.append({
        "part": part.id, "code": admitted.code, "reason": admitted.reason, "needs_store": refusal.reason,
        "installable": not _cloud_cell(),
    })


def _cloud_cell() -> bool:
    from .. import cloud_cell

    return cloud_cell.cloud_mode_enabled()


# --- a held pack: resolutions of held parts --------------------------------------------------------------------------


def _plan_held(root: Path, plan: Plan, held: record_mod.PackRecord, resolved: dict[str, tuple[str, Any]]) -> None:
    """The plan of an install at the installed version: only a held part's resolution changes anything."""
    if resolved and held.plan.get("source_digest") != plan.pack.digest:
        raise PackError("PACK_SOURCE_CHANGED", "this source differs from the installed pack.",
                        f"Use the installed source of {held.id} {held.version}, or upgrade to a higher version.")
    pages = held.part_pages()
    plan.identities, plan.methods, plan.links = build.symbols_from_record(root, plan.pack, held)
    inventory = collisions.Inventory(root)
    for item in plan.pack.parts:
        landed = held.parts.get(item.id)
        verb = resolved.get(item.id)
        if verb is not None and verb[0] in COLLISION_VERBS:
            raise PackError("PACK_RESOLUTION_INVALID", f"{verb[0]} resolves a collision, and {item.id!r} is already installed.",
                            "Resolve a held part with take_pack, keep_mine or accept_differences.", part=item.id)
        if landed is None:
            plan.parts.append(PartPlan(item.id, item.kind, SKIP_ACTION, None, None, {"note": "not part of the installed record"}))
            continue
        page = landed.target if landed.kind == KIND_SKILL else pages.get(item.id)
        action, detail = PRESENT, {}
        if verb is not None:
            if landed.held is None:
                raise PackError("PACK_RESOLUTION_INVALID", f"{item.id!r} is not held, so {verb[0]} has nothing to resolve.",
                                f"Remove {item.id!r} from the resolutions.", part=item.id)
            action = RESOLVE
            detail = resolution_detail(root, plan, item, landed, verb[0], inventory, page)
        elif landed.held is not None:
            detail = {"held": landed.held, "note": "still held; resolve it with take_pack, keep_mine or accept_differences"}
        plan.parts.append(PartPlan(item.id, item.kind, action, landed.target, page, detail))
    if not any(item.action == RESOLVE for item in plan.parts):
        plan.notes.append(f"{plan.pack.id} {plan.pack.version} is already installed; nothing to apply.")


def resolution_detail(root: Path, plan: Plan, part: Part, landed: record_mod.PartRecord, verb: str,
                      inventory: collisions.Inventory, page: str | None) -> dict[str, Any]:
    if verb == TAKE_PACK and landed.disposition == record_mod.MAPPED and landed.kind == KIND_SKILL:
        raise PackError("PACK_RESOLUTION_INVALID", f"take_pack never changes a skill that you mapped, which {landed.id!r} is.",
                        "Use keep_mine to record the pack's new text as the base and keep your skill.", part=landed.id)
    detail: dict[str, Any] = {"resolution": verb, "held": landed.held}
    accepted = []
    if landed.disposition == record_mod.MAPPED and landed.kind == KIND_COLLECTION and landed.target:
        try:
            _manifest, text = inventory.resolve(landed.target, recorded_page=page)
        except (CollectionError, OpError) as error:
            raise_if_busy(error)
            before_hash = None
        else:
            before_hash = vault.content_hash(text)
            front = build.resolved_front(part, plan.identities, plan.methods, plan.links)
            hold, accepted = mapped.assessment(front, _current_front(text), landed.accepted_differences)
            detail["held"] = hold
            if verb == TAKE_PACK:
                detail["optional_fields"] = list(hold["proposed"]) if hold else []
    else:
        before_hash = apply.part_content_hash(root, landed, inventory=inventory, page=page)
    if verb == ACCEPT:
        if not accepted:
            raise PackError("PACK_RESOLUTION_INVALID", f"{part.id!r} has no blocking mapped difference to accept.",
                            "Use take_pack or keep_mine for it.", part=part.id)
        detail["accepted"] = accepted
    if verb == TAKE_PACK and before_hash is None:
        raise PackError("PACK_RESOLUTION_INVALID", f"the current {part.id!r} part cannot be read.",
                        "Restore the part or use keep_mine, then preview again.", part=part.id)
    if before_hash is not None:
        detail["before_hash"] = before_hash
    plan.observed[part.id] = {"target": landed.target, "before_hash": before_hash,
                             "held": detail["held"], "accepted": detail.get("accepted")}
    return detail


# --- the plan id and the preview -------------------------------------------------------------------------------------


def digest(root: Path, plan: Plan) -> None:
    if not plan.complete:
        plan.plan_id = None
        return
    plan.observed_digest = record_mod.plan_fingerprint({
        key: value for key, value in plan.observed.items() if isinstance(value, dict)
    })
    # Bind the persisted decisions as well as the observations, which can legitimately change during a partial write.
    plan.plan_id = record_mod.plan_fingerprint(plan.record_form())


def preview(root: Path, source: object, resolutions: object = None, *, surface: str = "remote") -> dict[str, Any]:
    """What install would do with this source, the resolutions that remain, and the ``plan_id`` that confirms a complete plan. Writes nothing."""
    from .source import open_source

    opened = open_source(Path(root), source, surface=surface)
    plan = build_plan(Path(root), opened, resolutions)
    return describe(plan, source)


# A collection part whose manifest text a call writes: a new one, a revision the upgrade applies, and a held one that takes the pack's text.
_WRITES_COLLECTION_TEXT = frozenset({CREATE, APPLY, RESOLVE})


def describe(plan: Plan, source: object = None) -> dict[str, Any]:
    pack = plan.pack
    creates = [item for item in plan.parts if item.action == CREATE]
    counts = {kind: sum(1 for item in creates if item.kind == kind) for kind in (KIND_COLLECTION, KIND_SKILL, KIND_VOCABULARY)}
    call = "pack.upgrade" if plan.mode == UPGRADE_MODE else "pack.install"
    if plan.mode == UPGRADE_MODE:
        from . import upgrade

        outcome = upgrade.preview_outcome(plan)
    elif plan.mode == "resolve":
        outcome = (f"{pack.title} {pack.version} is installed; this call would resolve "
                   f"{sum(1 for item in plan.parts if item.action == RESOLVE)} held part(s).")
    elif plan.mode == RESUME_MODE:
        outcome = f"{pack.title} {pack.version} has an unfinished install. Its original plan can resume.{WAY_OUT}"
    else:
        outcome = (f"Installing {pack.title} {pack.version} would create {counts[KIND_COLLECTION]} collection(s) and "
                   f"{counts[KIND_SKILL]} skill(s) and add vocabulary where {counts[KIND_VOCABULARY]} part(s) have new keys.")
    if plan.observed.get("skill_names_checked") is False:  # absent on a resumed plan, which ran no new check
        outcome += " " + switch.NAME_CHECK_INCOMPLETE
    if plan.preconditions:
        first = plan.preconditions[0]
        outcome += (" It cannot install on this vault: " + first["reason"] if not first["installable"]
                    else f" It cannot install yet: {first['reason']}")
    elif plan.needs:
        outcome += f" It needs {len(plan.needs)} resolution(s) before it can be confirmed: " + "; ".join(item["fix"] for item in plan.needs[:3])
    else:
        outcome += (f" Show the full skill and collection text, decoded fields and proposed additions in code blocks. Wait for the owner's approval of this plan, "
                    f"then call {call} with plan_id {plan.plan_id}.")
    return {
        "outcome": outcome,
        "pack": {"id": pack.id, "version": pack.version, "title": pack.title, "description": pack.description},
        "plan_id": plan.plan_id,
        "parts": [item.as_dict() for item in plan.parts],
        "skills": [{"part": part.id, "name": skill_name(part), "text": part.text, "frontmatter": mapped._plain(part.frontmatter)} for part in pack.parts
                   if part.kind == KIND_SKILL],
        # The plan_id binds each collection manifest, so the approver reads the text that install or upgrade will write.
        "collections": [{"part": item.id, "text": pack.part(item.id).text,
                         "frontmatter": mapped._plain(pack.part(item.id).frontmatter)} for item in plan.parts
                        if item.kind == KIND_COLLECTION and item.action in _WRITES_COLLECTION_TEXT],
        "vocabulary": [{"part": item.id, "registry": item.target,
                        "entries": {key: pack.part(item.id).entries[key] for key in item.detail["adds"]}}
                       for item in plan.parts if item.kind == KIND_VOCABULARY and item.detail.get("adds")
                       and item.action != COLLISION and not item.already_landed],
        "capabilities": [capability.as_dict() for capability in pack.capabilities],
        "preconditions": plan.preconditions,
        "needs": plan.needs,
        "notes": plan.notes,
        "diagnostics": {"mode": plan.mode, "storage": plan.strategy, "source": _label(source),
                        "skill_name_check": "checked" if plan.observed.get("skill_names_checked") else "not checked"},
    }


def _label(source: object) -> str:
    from .source import describe as label

    return label(source)
