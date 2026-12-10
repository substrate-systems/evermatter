"""Install (design D7, D8; tasks 2.5 to 2.10): ordered, resumable and never half-live.

The confirmed plan is recorded before any part is written, each landed part is recorded as it lands, and the skills stay
switched off until the last step applies the switch rule. A second run of the same install resumes the recorded plan.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import create_file, record_memory, vault, writer_lease
from .. import structured_collections as collections
from ..cli_ops import OpError
from ..save_answer import BUSY_CODE
from . import build, canonical, collisions, switch, symbols, vocab
from . import plan as plan_mod
from . import record as record_mod
from .errors import PackError
from .format import KIND_COLLECTION, KIND_SKILL, KIND_VOCABULARY, Pack
from .plan import CREATE, MAP_ACTION, PRESENT, RESOLVE, SKIP_ACTION, Plan
from .source import REMOTE, OpenedSource, open_source


def install(root: Path, source: object, resolutions: object = None, plan_id: str | None = None, *, surface: str = REMOTE) -> dict[str, Any]:
    """Apply the confirmed plan for ``source``, resume the recorded one, or resolve held parts of the installed version."""
    root = Path(root)
    opened = open_source(root, source, surface=surface)
    pack = opened.pack
    record = record_mod.read(root)
    entry = record.pack(pack.id)
    if entry is not None and entry.state == record_mod.INSTALLING and entry.version == pack.version and plan_id == entry.plan_id:
        return _resume(root, opened, record, entry, resolutions)
    plan = plan_mod.build_plan(root, opened, resolutions)
    if plan.mode == plan_mod.UPGRADE_MODE:
        if entry.version == pack.version:
            raise PackError("PACK_UPGRADE_UNFINISHED", f"an upgrade of {pack.id} to {pack.version} is unfinished.",
                            "Call pack.upgrade with this source and the plan_id of its preview to finish it.", target=pack.version)
        raise PackError("PACK_VERSION_DIFFERS", f"the vault holds {pack.id} {entry.version}, and this source is {pack.version}, a higher version.",
                        f"Call {plan_mod.PREVIEW_CALL} with this source, then pack.upgrade with its plan_id. pack.install writes the installed version only.",
                        installed=entry.version, source=pack.version)
    if plan.mode == "resolve" and not any(item.action == RESOLVE for item in plan.parts):
        return {"outcome": f"{pack.title} {pack.version} is already installed; nothing changed.",
                "diagnostics": {"pack": pack.id, "version": pack.version, "state": entry.state if entry else None}}
    require_confirmed(plan, plan_id)
    if plan.mode == "resolve":
        return _resolve(root, plan, record, entry)
    return _run(root, opened, plan, record)


def require_confirmed(plan: Plan, plan_id: str | None) -> None:
    """Refuse a plan that is open, or that the caller did not confirm with the ``plan_id`` of its preview. The refusal names the operation's own call."""
    call = "pack.upgrade" if plan.mode == plan_mod.UPGRADE_MODE else "pack.install"
    if plan.preconditions:
        first = plan.preconditions[0]
        raise PackError(first["code"], f"this pack cannot be installed yet: {first['reason']}",
                        f"Meet the precondition, then call pack.preview and pass its plan_id to {call}.",
                        part=first["part"])
    if plan.needs:
        raise PackError("PACK_PLAN_INCOMPLETE", f"the plan is not complete: {plan.needs[0]['problem']}",
                        f"{plan.needs[0]['fix']} Then call pack.preview and pass its plan_id to {call}.", needs=plan.needs)
    if not plan_id:
        raise PackError("PACK_PLAN_NOT_CONFIRMED", f"{call} needs the plan_id that pack.preview returned, and none was given.",
                        f"Call {plan_mod.PREVIEW_CALL} with the same source and resolutions, show its skill text to the user, then pass its plan_id.")
    if plan_id != plan.plan_id:
        raise PackError("PACK_PLAN_CHANGED", "the pack, the resolutions or the vault changed since the plan was previewed, so nothing was written.",
                        f"Call {plan_mod.PREVIEW_CALL} again and pass the new plan_id.")


def why_of(plan: Plan, action: str) -> str:
    return f"pack {plan.pack.id} {plan.pack.version}: {action}"


# --- a fresh install and a resume ------------------------------------------------------------------------------------


def _resume(root: Path, opened: OpenedSource, record: record_mod.Record, entry: record_mod.PackRecord, resolutions: object) -> dict[str, Any]:
    """Run the recorded plan again. The source must be the recorded one, checked by its digest, not recomputed."""
    pack = opened.pack
    if entry.plan.get("source_digest") != pack.digest:
        raise PackError("PACK_SOURCE_CHANGED", "this source is not the one that the unfinished install recorded.",
                        f"Pass the source of {pack.id} {entry.version} that started the install.")
    recorded = {key: next(iter(value.items())) for key, value in entry.plan.get("resolutions", {}).items()}
    if resolutions and plan_mod.normalise(pack, resolutions) != recorded:
        raise PackError("PACK_PLAN_CHANGED", "these resolutions differ from the recorded plan of the unfinished install.",
                        "Leave the resolutions out to resume the recorded plan.")
    return execute(root, opened, plan_from_record(pack, entry), record)


def plan_from_record(pack: Pack, entry: record_mod.PackRecord, mode: str = "resume") -> Plan:
    """The plan that an operation recorded before it wrote anything, so a rerun resumes it without a new preview."""
    recorded = entry.plan
    plan = Plan(pack, mode, {key: next(iter(value.items())) for key, value in recorded.get("resolutions", {}).items()},
                strategy=recorded["strategy"], plan_id=entry.plan_id)
    for raw in recorded["parts"]:
        detail: dict[str, Any] = {key: raw[key] for key in ("adds", "accepted") if key in raw}
        plan.parts.append(plan_mod.PartPlan(raw["id"], raw["kind"], raw["action"], raw["target"], raw["page"], detail))
    plan_mod.assign_symbols(plan)
    return plan


def _run(root: Path, opened: OpenedSource, plan: Plan, record: record_mod.Record) -> dict[str, Any]:
    return execute(root, opened, plan, record)


def execute(root: Path, opened: OpenedSource, plan: Plan, record: record_mod.Record, run_class: type[_Run] | None = None) -> dict[str, Any]:
    run = (run_class or _Run)(root, plan, opened)
    run.begin(record)
    try:
        run.vocabulary()
        run.skills()
        run.collections()
        run.finish()
    except OpError as refusal:
        # A store that is still publishing the last create refuses the next one as busy. The record names the landed
        # parts, so the install ends here as a resumable pause and a rerun continues; any other refusal is raised.
        # It never waits and retries: a wait inside a store-thread command would stall the store's own thread.
        if refusal.code != BUSY_CODE:
            raise
        return run.paused()
    return run.result()


class _Run:
    """One install in progress: the record as last written and the identities that landed collections have."""

    def __init__(self, root: Path, plan: Plan, opened: OpenedSource) -> None:
        self.root, self.plan, self.opened, self.pack = root, plan, opened, plan.pack
        self.record: record_mod.Record
        self.entry: record_mod.PackRecord
        self.identities: dict[str, str] = {}
        self.summary: dict[str, Any] = {}

    # -- the record --

    #: The state that the record holds while this run lasts, and the words and call that a pause names.
    STATE, NOUN, CALL = record_mod.INSTALLING, "Install", "pack.install"
    #: An upgrade holds a record for each part already, with the base that its comparison reads, so a plan item never resets one.
    KEEPS_RECORDED_PARTS = False

    def begin(self, record: record_mod.Record) -> None:
        """Step 1 and 2: the confirmed plan and the kept source, written together before any part lands."""
        pack, plan = self.pack, self.plan
        entry_source = record_mod.source_rel(pack.id, pack.version)
        existing = record.pack(pack.id)
        parts = dict(existing.parts) if existing is not None else {}
        for item in plan.parts:
            if self.KEEPS_RECORDED_PARTS and item.id in parts:
                continue
            if item.action == MAP_ACTION:
                parts[item.id] = record_mod.PartRecord(item.id, item.kind, record_mod.MAPPED, item.target, base_version=pack.version)
            elif item.action == SKIP_ACTION:
                parts[item.id] = record_mod.PartRecord(item.id, item.kind, record_mod.SKIPPED)
        record.packs[pack.id] = record_mod.PackRecord(
            pack.id, pack.version, self.STATE, plan.plan_id or "", plan.record_form(),
            [capability.as_dict() for capability in pack.capabilities], record_mod.source_rel(pack.id, pack.version), parts)
        kept = [] if (self.root / entry_source).exists() else [record_mod.source_write(self.root, pack.id, pack.version, self.opened.zip_bytes)]
        self.record = record_mod.write(self.root, record, *kept)
        self._reload()
        self.identities = self._starting_identities()

    def _starting_identities(self) -> dict[str, str]:
        """The identity of each collection that exists before this run creates any: a mapped or landed one."""
        identities = {item.id: item.target for item in self.plan.parts
                      if item.kind == KIND_COLLECTION and item.action in (MAP_ACTION, PRESENT) and item.target}
        identities.update({key: value.target for key, value in self.entry.parts.items()
                           if value.kind == KIND_COLLECTION and value.target and value.disposition == record_mod.CREATED})
        return identities

    def _reload(self) -> None:
        self.entry = self.record.packs[self.pack.id]

    def land(self, part_record: record_mod.PartRecord) -> None:
        self.entry.parts[part_record.id] = part_record
        self.record = record_mod.write(self.root, self.record)
        self._reload()

    # -- vocabulary (step 3) --

    def vocabulary(self) -> None:
        for item in self.plan.parts:
            if item.kind != KIND_VOCABULARY or item.action != CREATE or item.id in self.entry.parts:
                continue
            part = self.pack.part(item.id)
            planned = list(item.detail.get("adds", []))
            state = vocab.classify(self.root, part)
            held_differently = [key for key in planned if key in state.collides]
            if held_differently:
                raise _unexpected(part.id, f"the vault now holds a different entry for {', '.join(held_differently)}")
            vocab.apply(self.root, part, state, why=why_of(self.plan, "install"))
            keys = vocab.entry_hashes(self.root, part, planned)
            self.land(record_mod.PartRecord(part.id, part.kind, record_mod.CREATED, state.registry, base_hash=canonical.vocabulary(keys),
                                            base_version=self.pack.version, keys=keys))

    # -- skills (step 4): written off from the first byte --

    def skills(self) -> None:
        placeholder = switch.off_status()
        for item in self.plan.parts:
            if item.kind != KIND_SKILL or item.action != CREATE or item.id in self.entry.parts:
                continue
            part = self.pack.part(item.id)
            page = str(item.page)
            current = _page_text(self.root, page)
            if current is not None:
                if canonical.skill(*build.page_parts(current)) not in build.skill_hashes(self.root, part, self.plan.links):
                    raise _unexpected(part.id, f"{page} holds a page that is not this pack's skill")
            else:
                front, body = build.skill_content(part, self.plan.links, status=placeholder)
                create_file.create_file(self.root, path=page, content=body, frontmatter=front)
            # The base is the page as the vault stored it, so an unedited page compares equal to it later.
            stored = canonical.skill(*build.page_parts(_page_text(self.root, page) or ""))
            status = switch.page_status(self.root, page)
            self.land(record_mod.PartRecord(part.id, part.kind, record_mod.CREATED, page, base_hash=stored, base_version=self.pack.version,
                                            declared_status=build.declared_status(part), written_status=status))

    # -- collections (step 5) --

    def collections(self) -> None:
        created = frozenset(item.id for item in self.plan.parts if item.kind == KIND_COLLECTION and item.action == CREATE)
        order = build.order(self.pack.parts, created=created)
        inventory = collisions.inventory(self.root)
        for part_id in order.collections:
            if part_id in self.entry.parts:
                continue
            part = self.pack.part(part_id)
            item = self.plan.part(part_id)
            leave_out = order.closing.get(part_id, frozenset())
            existing = inventory.at_path(str(item.page))
            if existing is not None:
                self._adopt(part, existing["collection_id"], leave_out)
            else:
                self._create(part, str(item.page), leave_out)
            self.land(record_mod.PartRecord(part.id, part.kind, record_mod.CREATED, self.identities[part_id], base_version=self.pack.version))
        for part_id, closing in order.closing.items():
            self._close(self.pack.part(part_id), self.identities[part_id], closing)

    def _text(self, part: Any, identity: str | None, leave_out: frozenset[str]) -> str:
        return build.collection_text(self.root, part, identity=identity, identities=self.identities, methods=self.plan.methods,
                                     links=self.plan.links, leave_out=leave_out, strategy=self.plan.strategy)

    def _create(self, part: Any, page: str, leave_out: frozenset[str]) -> None:
        # Each create is one step of the install's mutation, so the lease sees them as separate writes.
        with writer_lease.mutation_step(f"pack:{self.pack.id}:{part.id}"):
            result = record_memory.record_memory(self.root, action="create", manifest_path=page, manifest_text=self._text(part, None, leave_out),
                                                 why=why_of(self.plan, f"install {part.id}"), scaffold=True)
        self.identities[part.id] = result["collection_id"]

    def _adopt(self, part: Any, collection_id: str, leave_out: frozenset[str]) -> None:
        """A target that already holds the planned part, with no record entry, belongs to this install.

        The comparison reads the manifest's fields, not its body, because the page writer may rewrite a link in the body.
        """
        _manifest, text = record_memory.collection_manifest(self.root, collection_id)
        have = canonical.collection(build.page_parts(text)[0], "")
        wanted = {canonical.collection(build.resolved_front(part, self.identities, self.plan.methods, leave_out=variant), "")
                  for variant in {leave_out, frozenset()}}
        if have not in wanted:
            raise _unexpected(part.id, "a collection that is not this pack's part already exists at its target")
        self.identities[part.id] = collection_id

    def _close(self, part: Any, collection_id: str, closing: frozenset[str]) -> None:
        """Add the references that close a cycle, by a guarded revise of the collection that create left without them."""
        manifest, text = record_memory.collection_manifest(self.root, collection_id)
        declared = {item.collection for item in collections.declared_references(manifest.schema)}
        if {self.identities[target] for target in closing} <= declared:
            return
        revised = build.revision_text(part, text, identities=self.identities, methods=self.plan.methods, links=self.plan.links)
        guards = record_memory.record_memory(self.root, action="inspect", collection=collection_id)["lifecycle_guards"]
        with writer_lease.mutation_step(f"pack:{self.pack.id}:{part.id}:close"):
            record_memory.record_memory(self.root, action="revise", collection=collection_id, manifest_text=revised,
                                        why=why_of(self.plan, f"install {part.id}: add the references that close a cycle"), **guards)

    def _full_hash(self, part: Any) -> str:
        return canonical.collection(build.resolved_front(part, self.identities, self.plan.methods), symbols.resolve_prose(part.body, self.plan.links))

    # -- the last step (7) --

    def finish(self) -> None:
        self.settle_bases(self.plan.parts)
        self.close(record_mod.INSTALLED, "install")

    def settle_bases(self, items: list[plan_mod.PartPlan]) -> None:
        """Record, for each part this run landed or mapped, the hash that a later comparison starts from."""
        pack = self.pack
        for item in items:
            landed = self.entry.parts.get(item.id)
            if landed is None or landed.kind == KIND_VOCABULARY or landed.disposition == record_mod.SKIPPED:
                continue
            part = pack.part(item.id)
            if landed.kind == KIND_COLLECTION and landed.disposition == record_mod.CREATED:
                # The base is the manifest as the vault holds it now, with every cycle closed.
                landed.base_hash = canonical.collection(*build.page_parts(record_memory.collection_manifest(self.root, landed.target)[1]))
            elif landed.kind == KIND_COLLECTION:
                landed.base_hash = self._full_hash(part)
            elif landed.disposition == record_mod.MAPPED:
                landed.base_hash = build.skill_hash(part, self.plan.links)
            landed.base_version = pack.version

    def close(self, state: str, what: str) -> None:
        """The last step: the pack's settled state, then the one switch rule, then one record write."""
        self.entry.state = state
        self.summary = switch.apply(self.root, self.entry, self.pack, why=why_of(self.plan, f"{what}: apply the skill switch rule"))
        self.record = record_mod.write(self.root, self.record)
        self._reload()

    def paused(self) -> dict[str, Any]:
        landed = [part.id for part in self.entry.parts.values() if part.disposition == record_mod.CREATED]
        outcome = (f"{self.NOUN} of {self.pack.title} {self.pack.version} paused: the collection store is still finishing its last write. "
                   f"Run {self.CALL} again with the same source in a few seconds; it resumes after {len(landed)} landed part(s).")
        return {"outcome": outcome, "paused": True, "held": [],
                "parts": [{"part": part.id, "kind": part.kind, "disposition": part.disposition, "target": part.target}
                          for part in self.entry.parts.values()],
                "diagnostics": {"plan_id": self.entry.plan_id, "state": self.entry.state, "source": self.entry.source}}

    def result(self) -> dict[str, Any]:
        pack, summary = self.pack, self.summary
        landed = [part for part in self.entry.parts.values() if part.disposition == record_mod.CREATED]
        held = summary.get("held", [])
        if held:
            outcome = (f"Installed {pack.title} {pack.version}, and its skills stay off: {', '.join(held)} "
                       "differs from the collection it was mapped onto. Review the held part to switch them on.")
        else:
            outcome = f"Installed {pack.title} {pack.version}: {len(landed)} part(s) created, skills on."
        return {"outcome": outcome, "held": held,
                "parts": [{"part": part.id, "kind": part.kind, "disposition": part.disposition, "target": part.target}
                          for part in self.entry.parts.values()],
                "diagnostics": {"plan_id": self.entry.plan_id, "state": self.entry.state, "source": self.entry.source, "switch": summary}}


def _unexpected(part_id: str, why: str) -> PackError:
    return PackError("PACK_RESUME_UNEXPECTED_TARGET", f"install stopped at {part_id!r}: {why}.",
                     f"Move or rename what is at the target of {part_id!r}, or map the part onto it with pack.preview, then run pack.install again.",
                     part=part_id)


def _page_text(root: Path, page: str) -> str | None:
    path = root / page
    return vault.read_guarded_text(root, path)[0] if path.is_file() else None


# --- resolving held parts of the installed version -------------------------------------------------------------------


def _resolve(root: Path, plan: Plan, record: record_mod.Record, entry: record_mod.PackRecord) -> dict[str, Any]:
    from .held import resolve

    return resolve(root, plan, record, entry)
