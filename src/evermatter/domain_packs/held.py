"""Resolving a held part (design D6, D8, D9; tasks 2.10, 5.3): a confirmed install at the installed version, or an upgrade, applies it.

A part is held when a mapped collection has a blocking difference, or when an upgrade found a part that it must not
change on its own. Every resolution ends by applying the switch rule.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .. import context_refs, review_state, vault
from ..audit import AuditFinding
from ..cli_ops import OpError
from ..collection_store.connection import CollectionStoreError
from ..governance import egress
from ..governance.principal import effective_principal
from ..structured_collections import CollectionError
from . import HOLD_REVIEW_CATEGORY as CATEGORY
from . import HOLD_REVIEW_NAMESPACE as NAMESPACE
from . import apply, build, canonical, collisions, compare, switch, symbols
from . import record as record_mod
from .errors import PackError, checkpoint
from .format import KIND_SKILL, MAX_PART_BYTES, Pack
from .plan import ACCEPT, RESOLVE, TAKE_PACK, Plan
from .source import read_kept_version

#: A diff that the item carries is cut here and says so, so one large manifest cannot fill the queue.
DIFF_LINES = 40
DIFF_INPUT_LINES = 2000


def resolve(root: Path, plan: Plan, record: record_mod.Record, entry: record_mod.PackRecord) -> dict[str, Any]:
    """Apply each resolution of the plan to its held part, apply the switch rule, and record the outcome."""
    pack = plan.pack
    root = Path(root)
    if entry.switch_pending is None:
        entry.plan, entry.plan_id = plan.record_form(), str(plan.plan_id)
        entry.switch_pending = "install"
        record = record_mod.write(root, record)
        entry = record.installed()
    for item in plan.parts:
        if item.action != RESOLVE or item.id in entry.completed:
            continue
        checkpoint()
        entry.completed[item.id] = resolve_part(root, pack, record, entry.parts[item.id], plan.resolutions[item.id][0],
                                                item.detail, page=item.page, why=f"pack {pack.id} {pack.version}")
        record = record_mod.write(root, record)
        entry = record.installed()
    summary = switch.apply(root, record, pack, why=f"pack {pack.id} {pack.version}: resolve held parts")
    outcome = " ".join(entry.completed.values())
    entry.completed.clear()
    entry.switch_pending = None
    record_mod.write(root, record)
    held = [item.id for item in entry.parts.values() if item.in_pack and item.held]
    if summary["held"]:
        outcome += f" Managed skills stay off until you resolve {', '.join(summary['held'])}."
    outcome += switch.exceptions(summary)
    return {"outcome": outcome, "held": held, "diagnostics": {"plan_id": plan.plan_id, "switch": summary}}


def resolve_part(root: Path, pack: Pack, record: record_mod.Record, landed: record_mod.PartRecord, verb: str,
                 detail: dict[str, Any], *, page: str | None, why: str) -> str:
    """Apply one resolution to a held part and say what it did. A change that the part's own rules refuse leaves the part held."""
    entry = record.installed()
    part = pack.part(landed.id)
    before_hash = detail.get("before_hash")
    accepted = detail.get("accepted", [])
    mapped_part = landed.disposition == record_mod.MAPPED
    pending = entry.taking
    entry.taking = {}
    resumed = None
    if verb in (TAKE_PACK, ACCEPT) and (before_hash is None or apply.part_content_hash(root, landed, page=page) != before_hash):
        if (verb != TAKE_PACK or pending.get("id") != landed.id
                or apply.part_content_hash(root, landed, page=page, canonical_manifest=True) != pending["after"]):
            return f"Your {landed.id} part changed after preview and stays held. Preview the resolution again."
        resumed = pending["base"]

    def remember(after: str, base: str) -> None:
        # Keep the exact intended result across the gap between a governed edit and its completion record.
        entry.taking = {"id": landed.id, "after": after, "base": base}
        record.guard = record_mod.write(root, record).guard
        entry.taking = {}

    if verb == ACCEPT:
        landed.accepted_differences = sorted({*landed.accepted_differences, *accepted})
        said = (f"Accepted {len(accepted)} difference(s) for {landed.id}: the pack's skill may fail to write rows "
                "until you adapt the skill or the collection.")
    elif verb == TAKE_PACK and mapped_part:
        names = detail.get("optional_fields", [])
        if names:
            refused = None if resumed else apply.revise_collection(
                root, str(landed.target), part, apply.bindings_from_record(root, pack, entry),
                page=page, step=f"pack:{pack.id}:{landed.id}", why=f"{why}: add {', '.join(names)}",
                expected_hash=before_hash, optional_fields=names, remember=remember,
            )
            if isinstance(refused, apply.Refused):
                return (f"Your {landed.id} collection stays held. No fields were added. {refused.reason} "
                        "Revise the collection yourself or review and accept the differences.")
            said = f"Added {', '.join(names)} to your {landed.id} collection."
        else:
            said = f"The pack has no optional field to add to your {landed.id} collection. It was left as it is."
    elif verb == TAKE_PACK:
        refused = _apply_created(root, pack, entry, landed, part, before_hash, why, remember, resumed)
        if refused is not None:
            landed.held = {**(landed.held or {}), "reason": compare.NEEDS_NEW_COLLECTION if refused.needs_new_collection else compare.REVISE_REFUSED,
                           "note": refused_note(landed.id, refused)}
            return f"Your {landed.id} part stays as it is and stays held: {refused_note(landed.id, refused)}"
        said = f"Replaced your {landed.id} part with the pack's version."
    else:
        said = f"Kept your {landed.id} part as it is."
    if not (verb == TAKE_PACK and not mapped_part):
        _rebase(root, pack, entry, landed)
    # The switch rule re-derives a hold for blocking differences; an upgrade's own hold clears here, because it was decided against a version this call replaces.
    if landed.held is not None and landed.held.get("reason") != switch.BLOCKING:
        landed.held = None
    return said


def refused_note(part_id: str, refused: apply.Refused) -> str:
    if refused.needs_new_collection:
        return f"the new version of {part_id} changes its natural key or storage, so this version of the pack needs a new collection ({refused.reason})"
    return f"the vault refuses the new version of {part_id}: {refused.reason}"


def _apply_created(root: Path, pack: Pack, entry: record_mod.PackRecord, landed: record_mod.PartRecord, part: Any,
                   before_hash: str | None, why: str, remember: Callable[[str, str], None], resumed: str | None) -> apply.Refused | None:
    """Give a part that the pack created its new version and record the part as the vault now stores it."""
    bindings = apply.bindings_from_record(root, pack, entry)
    if landed.kind == KIND_SKILL:
        try:
            landed.base_hash = resumed or apply.edit_skill(
                root, landed, part, bindings, expected_content=before_hash, remember=remember,
                why=f"{why}: take the pack's version of {landed.id}",
            )
        except PackError as error:
            # The page writer refuses some skill edits that a create accepts. The part is held with the reason; it never strands the call.
            return apply.Refused(error.code, error.reason)
        landed.skill_base_fields = build.skill_fields(part)
        landed.declared_status = build.declared_status(part)
    else:
        result = resumed or apply.revise_collection(
            root, str(landed.target), part, bindings, page=entry.part_pages().get(landed.id),
            step=f"pack:{pack.id}:{landed.id}", why=f"{why}: take the pack's version of {landed.id}",
            expected_hash=before_hash, remember=remember,
        )
        if isinstance(result, apply.Refused):
            return result
        landed.base_hash = result
    landed.base_version = pack.version
    apply.bind_base(landed, part, entry)
    return None


def _rebase(root: Path, pack: Pack, entry: record_mod.PackRecord, landed: record_mod.PartRecord) -> None:
    """Record the pack's version of the part as its base, as every resolution does."""
    identities, methods, links = build.symbols_from_record(root, pack, entry)
    part = pack.part(landed.id)
    if landed.kind == KIND_SKILL:
        landed.base_hash = build.skill_hash(part, links)
        landed.skill_base_fields = build.skill_fields(part)
    else:
        landed.base_hash = canonical.collection(build.resolved_front(part, identities, methods, links), symbols.resolve_prose(part.body, links))
    landed.base_version = pack.version
    apply.bind_base(landed, part, entry)


# --- the review family ----------------------------------------------------------------------------------------------


def findings(vault_root: Path) -> tuple[list[AuditFinding], str | None]:
    found, status, _ = review_page(vault_root)
    return found, status


def review_page(vault_root: Path, *, limit: int = 0, select: Callable[[HeldPart], bool] | None = None,
                continuation: str | None = None) -> tuple[list[AuditFinding], str | None, str | None]:
    """Bound records visited as well as findings emitted, even when the owner dismissed every hold."""
    root = Path(vault_root)
    if not egress.unrestricted_content_access(root, effective_principal()):
        return [], None, None
    start, sep, first_part = (continuation or "").partition("/")
    if continuation is not None and (not start or (sep and not symbols.SLUG.fullmatch(first_part))):
        raise ValueError("Invalid pack review continuation. Restart the list without a continuation.")
    found = []
    try:
        keys, more = record_mod.page_keys(root, start)
    except PackError:
        return [], "unknown", None
    status = "partial" if more or start else None
    for key in keys:
        try:
            raw, _guard = record_mod.read_document(root, key)
            parts = record_mod.part_documents(raw)
            for part_id in sorted(parts):
                if key == start and part_id < first_part:
                    continue
                value = parts[part_id]
                if not isinstance(value, dict):
                    raise ValueError("a pack part must be a keyed record")
                if value.get("held") is None:
                    continue
                entry = record_mod.PackRecord.from_dict(raw, part_id=part_id)
                opened = HeldPart(entry, entry.parts[part_id], parts)
                if select is not None and not select(opened):
                    continue
                if limit > 0 and len(found) == limit:
                    return found, status or "partial", f"{key}/{part_id}"
                found.append(opened.finding())
        except (PackError, ValueError, TypeError, KeyError):
            status = "unknown"
    return found, status, more


def reference(meta: Mapping[str, Any]) -> str:
    return f"{context_refs.SCHEME}://{NAMESPACE}{meta['pack']}/{meta['part']}"


def _signal(pack: str, version: str, part: str, base: str | None, hold: Mapping[str, Any]) -> dict[str, Any]:
    # A decision belongs to this part and version of the hold, regardless of the path of its page.
    change = json.dumps([version, base, hold], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return {"pack": pack, "part": part, "pack_version": version, "base_version": base,
            "review_partition": f"{CATEGORY}:{pack}:{part}", "signal_version": hashlib.sha256(change.encode()).hexdigest()}


def triage_identity(meta: dict[str, Any]) -> tuple[str, str, str]:
    ref = reference(meta)
    return ref, review_state.item_id(ref, partition=meta["review_partition"]), review_state.component_fingerprint(
        target_ref=ref, reason={"category": CATEGORY, "meta": meta}, related_refs=[],
    )


@dataclass(frozen=True, slots=True)
class HeldPart:
    entry: record_mod.PackRecord
    part: record_mod.PartRecord
    raw_parts: dict[str, Any]

    @property
    def path(self) -> str:
        return _page_of(self.entry, self.part)

    def signal(self) -> dict[str, Any]:
        return _signal(self.entry.id, self.entry.version, self.part.id, self.part.base_version, self.part.held or {})

    def finding(self) -> AuditFinding:
        return _finding(self.entry, self.part)


def lookup(root: Path, ref: str) -> HeldPart:
    """Fetch one held part by its pack and part keys, with owner access checked before reading."""
    keys = (context_refs.parse_ref(ref, NAMESPACE) or "").split("/")
    if len(keys) != 2 or not all(symbols.SLUG.fullmatch(key) for key in keys):
        raise ValueError("INVALID_REVIEW_REFERENCE: expected a pack id and part id")
    pack_id, part_id = keys
    missing = "REVIEW_ITEM_NOT_FOUND: no current held part for this review item"
    if not egress.unrestricted_content_access(root, effective_principal()):
        raise ValueError(missing)
    if not os.path.lexists(root / record_mod.record_rel(pack_id)):
        raise ValueError(missing)
    raw, _guard = record_mod.read_document(root, record_mod.record_key(pack_id))
    try:
        raw_parts = record_mod.part_documents(raw)
        entry = record_mod.PackRecord.from_dict(raw, part_id=part_id)
    except (ValueError, KeyError, TypeError) as error:
        raise record_mod.unreadable() from error
    part = entry.parts.get(part_id)
    if part is None or part.held is None:
        raise ValueError(missing)
    return HeldPart(entry, part, raw_parts)


def _finding(entry: record_mod.PackRecord, part_record: record_mod.PartRecord) -> AuditFinding:
    held = part_record.held or {}
    page = _page_of(entry, part_record)
    reason = held.get("reason")
    label = str(reason or "part mismatch").replace("_", " ")
    if reason == switch.BLOCKING and not held.get("differences"):
        label = "mapped collection unverified"
    elif reason == compare.REVISE_REFUSED:
        label = "update refused"
    detail = f"Pack {entry.id} {entry.version} · part {part_record.id} · {label}"
    if part_record.base_version and part_record.base_version != entry.version:
        detail += f" · base {part_record.base_version}"
    skills_off = reason == switch.BLOCKING or (part_record.kind != KIND_SKILL and part_record.disposition == record_mod.CREATED)
    return AuditFinding(
        category=CATEGORY, severity="warn", path=page,
        detail=detail + (" · managed skills off" if skills_off else ""),
        proposed_fix=_how_to_resolve(part_record, held),
        meta={**_signal(entry.id, entry.version, part_record.id, part_record.base_version, held),
              **({"note": held["note"]} if held.get("note") else {}),
              "reason": reason, "blocking": held.get("blocking", []), "proposed": held.get("proposed", {})},
    )


def context(root: Path, item: dict[str, Any], opened: HeldPart) -> dict[str, Any]:
    """Read the three versions only for the owner opening a single held part."""
    reason = next(reason for reason in item["reasons"] if reason["category"] == CATEGORY)
    meta = reason["meta"]
    entry, part = opened.entry, opened.part
    sources: dict[str, Pack | PackError] = {}
    pack = _pack_lines(root, opened, entry.version, sources)
    base = _pack_lines(root, opened, part.base_version, sources, old=True) if part.base_version else None
    user = _user_lines(root, entry, part)
    base_source = sources.get(part.base_version) if part.base_version else None
    diff = {"base_to_yours": _diff(base, user, "the page of your part", base_source),
            "base_to_pack": _diff(base, pack, "the kept source", base_source, sources.get(entry.version))}
    return {"item": {**item, "reasons": [{**reason, "meta": {**meta, "diff": diff}}]}}


def _how_to_resolve(part_record: record_mod.PartRecord, held: Mapping[str, Any]) -> str:
    """The exact calls that resolve a held part, with only the resolutions that apply to it."""
    first = (f'Call pack.preview with the pack source and the resolution {{"{part_record.id}": {{"take_pack": true}}}}, then pack.install with its '
             "plan_id; with a source of a higher version, call pack.upgrade instead. ")
    if held.get("reason") == switch.BLOCKING and not held.get("differences"):
        return "Check access to the mapped collection. Restore it if missing, then call pack.enable to check it again."
    if held.get("reason") == switch.BLOCKING:
        blocking = ", ".join(held.get("blocking", [])) or "the differences"
        return (f'{first}Use "take_pack" to add the pack\'s optional fields to your collection, "keep_mine" to keep it as it is, '
                f'or "accept_differences" to accept {blocking}.')
    if part_record.disposition == record_mod.MAPPED and part_record.kind == KIND_SKILL:
        return f'{first.replace("take_pack", "keep_mine")}Use "keep_mine" to record the pack\'s new text as the base and keep your skill.'
    if held.get("reason") == compare.DELETED:
        return f'{first.replace("take_pack", "keep_mine")}Use "keep_mine" to leave it deleted, or restore it first and then use "take_pack".'
    return (f'{first}Use "take_pack" to replace your part with the pack\'s version, or "keep_mine" to keep yours and record the '
            "pack's version as the base.")


def _page_of(entry: record_mod.PackRecord, part_record: record_mod.PartRecord) -> str:
    """The page that the held part stands on, as the recorded plan names it."""
    if part_record.kind == KIND_SKILL:
        return str(part_record.target)
    return str(entry.part_pages().get(part_record.id) or part_record.target)


def _user_lines(root: Path, entry: record_mod.PackRecord, part: record_mod.PartRecord) -> list[str] | None:
    """The part's text as lines from its page; None when the page cannot be read."""
    try:
        if part.kind == KIND_SKILL:
            found = switch.find_skill(root, part, limit=MAX_PART_BYTES) if part.skill_identity else None
            return _lines(*build.page_parts(found[1])) if found else None
        if not part.target:
            return None
        _, text = collisions.Inventory(root).resolve(part.target, recorded_page=entry.part_pages().get(part.id), limit=MAX_PART_BYTES)
        return _lines(*build.page_parts(text))
    except (CollectionError, CollectionStoreError, OpError, OSError, ValueError, vault.VaultPathError):
        return None


def _lines(front: Mapping[str, Any], body: str) -> list[str]:
    visible = {key: value for key, value in front.items() if key not in canonical.SYSTEM_AND_STORAGE}
    return json.dumps(visible, indent=1, sort_keys=True, ensure_ascii=False, default=str).splitlines() + ["---", *body.strip().splitlines()]


def _pack_lines(root: Path, opened: HeldPart, version: str, sources: dict[str, Pack | PackError], *, old: bool = False) -> list[str] | None:
    """The confirmed text of the part, with symbols resolved as the record's targets resolve them."""
    try:
        if version not in sources:
            try:
                sources[version] = read_kept_version(root, opened.entry, version)
            except PackError as error:
                sources[version] = error
        pack = sources[version]
        if isinstance(pack, PackError):
            return None
        part = pack.part(opened.part.id)
        dependencies = {key: record_mod.PartRecord.from_dict(opened.raw_parts[key])
                        for key in part.depends_on if key in opened.raw_parts}
        if old:
            dependencies = {key: replace(dependency, in_pack=True) for key, dependency in dependencies.items()}
        entry = replace(opened.entry, parts=dependencies)
        bindings = apply.bindings_from_record(root, pack, entry)
        if old:
            bindings = apply.base_bindings(opened.part, bindings)
        if part.kind == KIND_SKILL:
            front, body = build.skill_content(part, bindings.links, status=None)
        else:
            front = build.resolved_front(part, bindings.identities, bindings.methods, bindings.links)
            body = symbols.resolve_prose(part.body, bindings.links)
        if old:
            digest = canonical.skill if part.kind == KIND_SKILL else canonical.collection
            spellings = build.body_spellings(root, body, read_only=True) if part.kind == KIND_SKILL else (body,)
            for spelling in spellings:
                if digest(front, spelling) == opened.part.base_hash:
                    return _lines(front, spelling)
            return None
        return _lines(front, body)
    except (OSError, PackError, KeyError, ValueError, TypeError, OpError, CollectionError, vault.VaultPathError):
        return None


def _diff(old: list[str] | None, new: list[str] | None, new_name: str, *sources: Pack | PackError | None) -> dict[str, Any]:
    """A bounded unified diff; an unreadable side is said so, and never shown as an empty difference."""
    if old is None or new is None:
        remedies = dict.fromkeys(source.fix for source in sources if isinstance(source, PackError))
        return {"lines": [], "cut": 0, "unreadable": " ".join((f"{new_name} or the kept source could not be read.", *remedies))}
    if max(len(old), len(new)) > DIFF_INPUT_LINES:
        # The diff costs the product of the two lengths; DIFF_LINES bounds the output only.
        side = "Base" if len(old) > DIFF_INPUT_LINES else new_name.capitalize()
        return {"lines": [], "cut": 0, "unreadable": f"{side} over {DIFF_INPUT_LINES} lines · compare both versions in full"}
    lines = list(difflib.unified_diff(old, new, "base", "other", n=1, lineterm=""))
    return {"lines": lines[:DIFF_LINES], "cut": max(0, len(lines) - DIFF_LINES)}
