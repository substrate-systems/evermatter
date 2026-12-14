"""Install (design D7, D8; tasks 2.5 to 2.10): ordered, resumable and never half-live.

The confirmed plan is recorded before any part is written, each landed part is recorded as it lands, and the skills stay
switched off until the last step applies the switch rule. A second run of the same install resumes the recorded plan.
"""

from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path
from typing import Any

from .. import create_file, memory_refs, record_memory, vault, writer_lease
from .. import structured_collections as collections
from ..cli_ops import OpError
from ..collection_store.connection import CollectionStoreError
from ..save_answer import BUSY_CODE
from . import apply, build, canonical, collisions, switch, symbols, vocab
from . import plan as plan_mod
from . import record as record_mod
from .errors import WAY_OUT, PackError, Pause, checkpoint
from .format import KIND_COLLECTION, KIND_SKILL, KIND_VOCABULARY, Part
from .plan import CREATE, MAP_ACTION, PRESENT, RESOLVE, SKIP_ACTION, Plan
from .source import REMOTE, OpenedSource, open_source, read_kept


def install(root: Path, source: object, resolutions: object = None, plan_id: str | None = None, *, surface: str = REMOTE) -> dict[str, Any]:
    """Apply the confirmed plan for ``source``, resume the recorded one, or resolve held parts of the installed version."""
    root = Path(root)
    opened = open_source(root, source, surface=surface)
    pack = opened.pack
    record = record_mod.read(root, pack.id)
    entry = record.entry
    plan = plan_mod.build_plan(root, opened, resolutions, record=record)
    if plan.mode == plan_mod.UPGRADE_MODE:
        if entry.version == pack.version:
            raise PackError("PACK_UPGRADE_UNFINISHED", f"an upgrade of {pack.id} to {pack.version} is unfinished.",
                            f"Call pack.upgrade with this source and the plan_id of its preview to finish it.{WAY_OUT}", target=pack.version)
        raise PackError("PACK_VERSION_DIFFERS", f"the vault holds {pack.id} {entry.version}, and this source is {pack.version}, a higher version.",
                        f"Call {plan_mod.PREVIEW_CALL} with this source, then pack.upgrade with its plan_id. pack.install writes the installed version only.",
                        installed=entry.version, source=pack.version)
    if plan.mode == "resolve" and not any(item.action == RESOLVE for item in plan.parts):
        return {"outcome": f"{pack.title} {pack.version} is already installed; nothing changed.",
                "diagnostics": {"pack": pack.id, "version": pack.version, "state": entry.state if entry else None}}
    require_confirmed(plan, plan_id)
    if plan.mode == "resolve":
        try:
            return _resolve(root, plan, record, entry)
        except Pause as pause:
            return pause.result("install", entry)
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
                        f"Call {plan_mod.PREVIEW_CALL} with the same source and resolutions. Show the full skill and collection text and the additions. "
                        "Pass the plan_id after the owner approves that plan.")
    if plan_id != plan.plan_id:
        raise PackError("PACK_PLAN_CHANGED", "the pack, the resolutions or the vault changed since the plan was previewed, so nothing was written.",
                        f"Call {plan_mod.PREVIEW_CALL} again and pass the new plan_id.")


def why_of(plan: Plan, action: str) -> str:
    return f"pack {plan.pack.id} {plan.pack.version}: {action}"


# --- a fresh install and a resume ------------------------------------------------------------------------------------


def _run(root: Path, opened: OpenedSource, plan: Plan, record: record_mod.Record) -> dict[str, Any]:
    return execute(root, opened, plan, record)


def execute(root: Path, opened: OpenedSource, plan: Plan, record: record_mod.Record, run_class: type[_Run] | None = None) -> dict[str, Any]:
    run = (run_class or _Run)(root, plan, opened)
    existing = record.entry
    try:
        if existing is not None and existing.switch_pending is not None:
            run.resume(record, existing)
            run.complete_switch()
        else:
            run.begin(record)
            run.vocabulary()
            run.skills()
            run.collections()
            run.finish()
    except Pause as pause:
        return pause.result(run.CALL.removeprefix("pack."), run.entry)
    except (OpError, CollectionStoreError) as refusal:
        # A store that is still publishing the last create refuses the next one as busy. The record names the landed
        # parts, so the install ends here as a resumable pause and a rerun continues; any other refusal is raised.
        # It never waits and retries: a wait inside a store-thread command would stall the store's own thread.
        if refusal.code != BUSY_CODE:
            raise
        return run.paused(refusal)
    return run.result()


class _Run:
    """One install in progress: the record as last written and the identities that landed collections have."""

    def __init__(self, root: Path, plan: Plan, opened: OpenedSource) -> None:
        self.root, self.plan, self.opened, self.pack = root, plan, opened, plan.pack
        self.record: record_mod.Record
        self.entry: record_mod.PackRecord
        self.identities: dict[str, str] = {}
        self.summary: dict[str, Any] = {}
        self.did: list[dict[str, str]] = []

    # -- the record --

    #: The state that the record holds while this run lasts, and the words and call that a pause names.
    STATE, NOUN, CALL = record_mod.INSTALLING, "Install", "pack.install"
    #: An upgrade holds a record for each part already, with the base that its comparison reads, so a plan item never resets one.
    KEEPS_RECORDED_PARTS = False

    def begin(self, record: record_mod.Record) -> None:
        """Step 1 and 2: the confirmed plan and the kept source, written together before any part lands."""
        pack, plan = self.pack, self.plan
        existing = record.entry
        if existing is not None and existing.state == self.STATE:
            self.resume(record, existing)
            return
        # The current transition marks its drops. Older bases carry their own bindings and the archives keep the history.
        parts = {key: part for key, part in existing.parts.items() if part.in_pack} if existing is not None else {}
        for item in plan.parts:
            landed = parts.get(item.id)
            if self.KEEPS_RECORDED_PARTS and landed is not None and landed.in_pack:
                if item.action == plan_mod.GONE:
                    # Even a stopped upgrade must leave a dropped page under the owner's control.
                    parts[item.id] = record_mod.PartRecord(landed.id, landed.kind, landed.disposition, landed.target, in_pack=False)
                elif landed.kind == KIND_SKILL and landed.disposition == record_mod.CREATED and item.target != landed.target:
                    # The verified location belongs to the confirmed plan and must survive an interrupted upgrade.
                    parts[item.id] = replace(landed, target=item.target)
                continue
            parts.pop(item.id, None)
            if item.action == MAP_ACTION:
                parts[item.id] = record_mod.PartRecord(item.id, item.kind, record_mod.MAPPED, item.target, base_version=pack.version)
            elif item.action == SKIP_ACTION:
                parts[item.id] = record_mod.PartRecord(item.id, item.kind, record_mod.SKIPPED)
        earlier = {}
        if existing:
            for part in parts.values():
                if part.base_version and (digest := existing.source_digest(part.base_version)):
                    earlier[part.base_version] = digest
        record.entry = record_mod.PackRecord(
            pack.id, pack.version, self.STATE, plan.plan_id or "", plan.record_form(),
            [capability.as_dict() for capability in pack.capabilities], record_mod.source_rel(pack.id, pack.version), parts,
            creation_ids={item.id: build.new_identity() for item in plan.parts
                          if item.action == CREATE and item.kind in (KIND_SKILL, KIND_COLLECTION)},
            initial_status=switch.off_status(), earlier_sources=earlier, title=pack.title)
        self.record = record_mod.write(self.root, record, *self._kept_source())
        self._reload()
        self.identities = self._starting_identities()

    def resume(self, record: record_mod.Record, existing: record_mod.PackRecord) -> None:
        """Repair a missing archive from the same confirmed input before doing more work."""
        self.entry = existing
        kept = self._kept_source()
        self.record = record_mod.write(self.root, record, *kept) if kept else record
        self._reload()
        self.identities = self._starting_identities()

    def _kept_source(self) -> list[vault.PlannedWrite]:
        relative = record_mod.source_rel(self.pack.id, self.pack.version)
        if (self.root / relative).exists():
            read_kept(self.root, relative, self.pack.digest)
            return []
        return [record_mod.source_write(self.root, self.pack.id, self.pack.version, self.opened.zip_bytes)]

    def _starting_identities(self) -> dict[str, str]:
        """The identity of each collection that exists before this run creates any: a mapped or landed one."""
        identities = {item.id: item.target for item in self.plan.parts
                      if item.kind == KIND_COLLECTION and item.action in (MAP_ACTION, PRESENT) and item.target}
        identities.update({key: value.target for key, value in self.entry.parts.items()
                           if value.kind == KIND_COLLECTION and value.target and value.disposition == record_mod.CREATED})
        return identities

    def _reload(self) -> None:
        self.entry = self.record.installed()

    def land(self, part_record: record_mod.PartRecord) -> None:
        self.entry.parts[part_record.id] = part_record
        self.record = record_mod.write(self.root, self.record)
        self._reload()

    # -- vocabulary (step 3) --

    def apply_vocabulary(self, part: Part, item: plan_mod.PartPlan, why: str) -> tuple[vocab.VocabularyState, dict[str, str]]:
        # A retry may see old keys disappear. Only the additions in the confirmed plan may land.
        checkpoint()
        planned = list(item.detail.get("adds", []))
        state = vocab.classify(self.root, part, confirmed=planned)
        if state.collides:
            raise _unexpected(part.id, f"the vault now holds a different entry for {', '.join(state.collides)}")
        vocab.apply(self.root, part, state, why=why)
        return state, vocab.entry_hashes(self.root, part, planned)

    def vocabulary(self) -> None:
        for item in self.plan.parts:
            if item.kind != KIND_VOCABULARY or item.action not in (CREATE, PRESENT) or item.id in self.entry.parts:
                continue
            part = self.pack.part(item.id)
            state, keys = self.apply_vocabulary(part, item, why_of(self.plan, "install"))
            self.land(record_mod.PartRecord(part.id, part.kind, record_mod.CREATED, state.registry, base_hash=canonical.vocabulary(keys),
                                            base_version=self.pack.version, keys=keys, declared_keys=sorted(part.entries)))

    # -- skills (step 4): written off from the first byte --

    def skills(self) -> None:
        placeholder = self.entry.initial_status
        for item in self.plan.parts:
            if item.kind != KIND_SKILL or item.action != CREATE or item.id in self.entry.parts:
                continue
            part = self.pack.part(item.id)
            checkpoint()
            page = str(item.page)
            identity = self.entry.creation_ids[part.id]
            if _page_text(self.root, page) is None:
                front, body = build.skill_content(part, self.plan.links, status=placeholder)
                try:
                    create_file.create_file(self.root, path=page, content=body, frontmatter=front, _assign_identity=identity)
                except create_file.CreateFileError as error:
                    raise plan_mod.refused_skill(part.id, error) from error
            # The base is the page as the vault stored it, so an unedited page compares equal to it later.
            source = _page_text(self.root, page)
            if source is None or memory_refs.identity_from_markdown(source) != identity:
                raise _unexpected(part.id, f"{page} does not have the reserved identity")
            front, body = build.page_parts(source)
            stored = canonical.skill(front, body)
            if stored not in build.skill_hashes(self.root, part, self.plan.links):
                raise _unexpected(part.id, f"{page} does not match the skill this install created")
            self.land(record_mod.PartRecord(part.id, part.kind, record_mod.CREATED, page, base_hash=stored, base_version=self.pack.version,
                                            declared_status=build.declared_status(part), written_status=placeholder,
                                            skill_identity=identity, skill_base_fields=build.skill_fields(part)))

    # -- collections (step 5) --

    def collections(self) -> None:
        created = frozenset(item.id for item in self.plan.parts if item.kind == KIND_COLLECTION and item.action == CREATE)
        order = build.order(self.pack.parts, created=created)
        inventory = collisions.Inventory(self.root)
        for part_id in order.collections:
            if part_id in self.entry.parts:
                continue
            checkpoint()
            part = self.pack.part(part_id)
            item = self.plan.part(part_id)
            leave_out = order.closing.get(part_id, frozenset())
            existing = inventory.at_path(str(item.page))
            if existing is not None and existing.get("collection_id"):
                self._adopt(part, existing["collection_id"], leave_out)
            elif existing is not None:
                raise _unexpected(part.id, f"{item.page} holds a file that cannot be read as a collection")
            else:
                self._create(part, str(item.page), leave_out)
            identity = self.identities[part_id]
            self.land(record_mod.PartRecord(part.id, part.kind, record_mod.CREATED, identity,
                                            base_hash=apply.stored_collection_hash(self.root, str(item.page), identity), base_version=self.pack.version))
        for part_id, closing in order.closing.items():
            self._close(self.pack.part(part_id), self.identities[part_id], closing)

    def _text(self, part: Any, identity: str | None, leave_out: frozenset[str]) -> str:
        return build.collection_text(self.root, part, identity=identity, identities=self.identities, methods=self.plan.methods,
                                     links=self.plan.links, leave_out=leave_out, strategy=self.plan.strategy)

    def _create(self, part: Any, page: str, leave_out: frozenset[str]) -> None:
        # Each create is one step of the install's mutation, so the lease sees them as separate writes.
        with writer_lease.mutation_step(f"pack:{self.pack.id}:{part.id}"):
            result = record_memory.record_memory(self.root, action="create", manifest_path=page,
                                                 manifest_text=self._text(part, self.entry.creation_ids[part.id], leave_out),
                                                 why=why_of(self.plan, f"install {part.id}"), scaffold=True)
        if result["collection_id"] != self.entry.creation_ids[part.id]:
            raise _unexpected(part.id, "Records returned a different identity for the created collection")
        self.identities[part.id] = result["collection_id"]

    def _adopt(self, part: Any, collection_id: str, leave_out: frozenset[str]) -> None:
        """Only this operation's collection can have landed without a receipt."""
        if collection_id != self.entry.creation_ids[part.id]:
            raise _unexpected(part.id, "another collection already exists at its target")
        _manifest, text = record_memory.collection_manifest(self.root, str(self.plan.part(part.id).page))
        have = canonical.collection(*build.page_parts(text))
        bodies = build.body_spellings(self.root, symbols.resolve_prose(part.body, self.plan.links))
        wanted = {canonical.collection(build.resolved_front(part, self.identities, self.plan.methods, self.plan.links, leave_out=variant), body)
                  for variant in {leave_out, frozenset()} for body in bodies}
        if have not in wanted:
            raise _unexpected(part.id, "a collection that is not this pack's part already exists at its target")
        self.identities[part.id] = collection_id

    def _close(self, part: Any, collection_id: str, closing: frozenset[str]) -> None:
        """Add the references that close a cycle, by a guarded revise of the collection that create left without them."""
        manifest, text = record_memory.collection_manifest(self.root, str(self.plan.part(part.id).page))
        if manifest.collection_id != collection_id:
            raise _unexpected(part.id, "the collection at the planned path changed before the pack could close its references")
        landed = self.entry.parts[part.id]
        current_hash = canonical.collection(*build.page_parts(text))
        declared = {item.collection for item in collections.declared_references(manifest.schema)}
        if {self.identities[target] for target in closing} <= declared:
            if landed.closing_hash == current_hash:
                landed.base_hash, landed.closing_hash = current_hash, None
                self.land(landed)
            return
        checkpoint()
        if current_hash != landed.base_hash:
            raise _unexpected(part.id, "the owner edited the collection before the pack could close its references")
        revised = build.revision_text(part, text, identities=self.identities, methods=self.plan.methods, links=self.plan.links)
        guards = record_memory.record_memory(self.root, action="validate", collection=manifest.path, manifest_text=revised)["lifecycle_guards"]
        landed.closing_hash = canonical.collection(*build.page_parts(revised))
        self.land(landed)
        with writer_lease.mutation_step(f"pack:{self.pack.id}:{part.id}:close"):
            record_memory.record_memory(self.root, action="revise", collection=manifest.path, manifest_text=revised,
                                        why=why_of(self.plan, f"install {part.id}: add the references that close a cycle"), **guards)
        landed = self.entry.parts[part.id]
        landed.base_hash, landed.closing_hash = apply.stored_collection_hash(self.root, manifest.path, collection_id), None
        self.land(landed)

    def _full_hash(self, part: Any) -> str:
        return canonical.collection(build.resolved_front(part, self.identities, self.plan.methods, self.plan.links), symbols.resolve_prose(part.body, self.plan.links))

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
            apply.bind_base(landed, part, self.entry)
            if landed.disposition != record_mod.MAPPED:
                continue
            if landed.kind == KIND_COLLECTION:
                landed.base_hash = self._full_hash(part)
            else:
                landed.base_hash = build.skill_hash(part, self.plan.links)
            landed.base_version = pack.version

    def close(self, state: str, what: str) -> None:
        """Settle the parts durably before any of their skills can be served."""
        bases = {part.base_version for part in self.entry.parts.values() if part.in_pack}
        self.entry.earlier_sources = {version: digest for version, digest in self.entry.earlier_sources.items() if version in bases}
        checkpoint()
        self.entry.state = state
        self.entry.dropped = None
        self.entry.switch_pending = what
        self.record = record_mod.write(self.root, self.record)
        self._reload()
        self.complete_switch()

    def complete_switch(self) -> None:
        # Keep the original confirmation until every status write succeeds. A retry recognises statuses already written.
        self.summary = switch.apply(self.root, self.record, self.pack, why=why_of(self.plan, f"{self.entry.switch_pending}: switch skills"))
        self.entry.switch_pending = None
        self.did = [{"part": part, "did": text} for part, text in self.entry.completed.items()]
        self.entry.completed.clear()
        self.record = record_mod.write(self.root, self.record)
        self._reload()

    def paused(self, refusal: OpError | CollectionStoreError) -> dict[str, Any]:
        """End a run that the busy store stopped, as a pause that the same call resumes; the record names the parts that landed."""
        # The store sets up one new collection at a time, so a plan that creates collections shows how far the reruns have got.
        planned = [item.id for item in self.plan.parts if item.kind == KIND_COLLECTION and item.action == CREATE]
        landed = sum(1 for part_id in planned
                     if part_id in self.entry.parts and self.entry.parts[part_id].disposition == record_mod.CREATED)
        progress = f" {landed} of {len(planned)} new collections are set up." if planned else ""
        wait = _store_wait_seconds(refusal)
        when = f" in about {wait} second(s)" if wait is not None else ""
        outcome = (f"{self.NOUN} of {self.pack.title} {self.pack.version} paused because the collection store is busy.{progress} "
                   f"Run {self.CALL} again{when} with the same source and plan_id to continue. Skill changes may be incomplete.")
        return {"outcome": outcome, "paused": True, "held": [],
                "parts": [{"part": part.id, "kind": part.kind, "disposition": part.disposition, "target": part.target}
                          for part in self.entry.parts.values()],
                "diagnostics": {"plan_id": self.entry.plan_id, "state": self.entry.state, "source": self.entry.source}}

    def result(self) -> dict[str, Any]:
        pack, summary = self.pack, self.summary
        landed = [part for part in self.entry.parts.values() if part.disposition == record_mod.CREATED]
        held = summary.get("held", [])
        if held:
            outcome = f"Installed {pack.title} {pack.version}. Managed skills stay off until you resolve {', '.join(held)}."
        else:
            outcome = f"Installed {pack.title} {pack.version}: {len(landed)} part(s) created."
        return {"outcome": outcome + switch.exceptions(summary), "held": held,
                "parts": [{"part": part.id, "kind": part.kind, "disposition": part.disposition, "target": part.target}
                          for part in self.entry.parts.values()],
                "diagnostics": {"plan_id": self.entry.plan_id, "state": self.entry.state, "source": self.entry.source, "switch": summary}}


def _store_wait_seconds(refusal: OpError | CollectionStoreError) -> int | None:
    """The wait that the store itself reports for a busy refusal; None when it names none, and the caller reruns the same plan_id."""
    wait_ms = refusal.details.get("retry_after_ms") if isinstance(refusal, OpError) else None
    if isinstance(wait_ms, bool) or not isinstance(wait_ms, (int, float)) or not math.isfinite(wait_ms):
        return None
    return max(1, round(wait_ms / 1000))


def _unexpected(part_id: str, why: str) -> PackError:
    return PackError("PACK_RESUME_UNEXPECTED_TARGET", f"install stopped at {part_id!r}: {why}.",
                     f"Move or rename what is at the target of {part_id!r}, then run pack.install again with the same source and plan_id.",
                     part=part_id)


def _page_text(root: Path, page: str) -> str | None:
    path = root / page
    return vault.read_guarded_text(root, path)[0] if path.is_file() else None


# --- resolving held parts of the installed version -------------------------------------------------------------------


def _resolve(root: Path, plan: Plan, record: record_mod.Record, entry: record_mod.PackRecord) -> dict[str, Any]:
    from .held import resolve

    return resolve(root, plan, record, entry)
