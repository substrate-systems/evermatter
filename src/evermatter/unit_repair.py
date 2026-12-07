"""Restore, attach, or retire the exact binding that a unit review item names."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

from . import (
    attention,
    markdown_regions,
    review_state,
    semantic_blocks,
    semantic_units,
    semantic_writes,
    vault,
)
from .cli_ops import OpError
from .unit_edges import StoredPlan, plan_retire
from .unit_moves import _body_text, _rename_anchor, _revision
from .unit_references import locate
from .vault_store import mode, read, referrer_review, relationships, unit_anchors

MODE = "unit-reference-resolve"
# The fields and choices of the review repair command are a closed tool contract.
REQUIRED_FIELDS = ("review_ref", "item_version", "choice", "why")
FIELDS = (*REQUIRED_FIELDS, "target_unit_ref")


def _body_with_name(raw: str, unit: semantic_units.SemanticUnit, name: str, *, logical: bool) -> str:
    body = vault.parse_frontmatter(raw.replace("\r\n", "\n").replace("\r", "\n"))[1]
    start, end = unit.span.start_offset, unit.span.end_offset
    text = body[start:end]
    if logical:
        ending = text[len(text.rstrip("\n")):]
        changed = _rename_anchor(text.rstrip("\n"), unit, name) + ending
    else:
        offset = semantic_blocks.body_offset(text)
        blocks = markdown_regions.obsidian_blocks(text[offset:])
        paragraph_end = blocks.first_paragraph_end
        if paragraph_end is None:
            raise OpError("UNIT_EMBED_NO_PARAGRAPH", "the chosen unit needs a paragraph for its block name")
        if blocks.first_paragraph_marker is not None:
            raise OpError("UNIT_REPAIR_TARGET_NAMED", "choose a unit whose first paragraph is free for this block name")
        at = offset + paragraph_end
        changed = text[:at] + " ^" + name + text[at:]
    return _body_text(raw, body[:start] + changed + body[end:])


def resolve(
    root: Path, *, reference: str | None, item_version: str | None, choice: str | None,
    why: str | None, target: str | None,
) -> dict:
    """Perform the named repair through the current page and relationship guards."""
    # The unit-reference repair contract fixes these three action names.
    choices = {"restore", "attach", "retire"}  # nosemgrep: ep-word-set -- closed repair actions.
    if not reference or not item_version or not why or not why.strip() or choice not in choices:
        raise OpError("UNIT_REPAIR_INVALID", "pass the review ref, fingerprint, repair choice and reason")
    if (choice == "retire") == bool(target):
        raise OpError("UNIT_REPAIR_INVALID", "restore and attach require the exact target unit reference")
    if not mode.store_mode_for_reads(root):
        raise OpError("UNIT_STORE_MODE_REQUIRED", "this operation requires a store-mode vault")
    with read.request_snapshot(root), read.snapshot(root) as snapshot:
        item = attention.item_by_ref(root, reference, expected_fingerprint=item_version)
        subject = referrer_review.subject_of(item)
        if subject is None or subject.kind != "detached":
            raise OpError("UNIT_REPAIR_INVALID", "choose a detached unit reference review item")
        if not referrer_review.ready(snapshot.connection):
            raise OpError(read.DERIVED_BEHIND, "the unit references are being derived", "Retry the repair.")
        path, name = subject.path, subject.fragment.removeprefix("^")
        if not semantic_units.is_unit_anchor_shaped(subject.fragment):
            raise OpError("UNIT_REPAIR_INVALID", "the reference needs a unit block name")
        raw, guard = vault.read_guarded_text(root, root / path)
        store_guard = _revision(snapshot, path, guard.expected_content_hash)
        meta = snapshot.page_meta(path)
        parent_ref = relationships.page_reference(meta.frontmatter_json)
        locations = {(path, name, parent_ref), (path, name, None)}
        identities = relationships.identities_at(snapshot.connection, locations)
        prior = identities.get((path, name, parent_ref)) or identities.get((path, name, None))
        plan = plan_retire(root, prior.locator, reason=why) if choice == "retire" and prior else None
        changed = raw
        landing = None
        if target:
            if vault.in_append_only_tree(path) is not None:
                raise OpError("UNIT_PAGE_NOT_WRITABLE", f"the unit's home, {path}, is append-only")
            located = locate(root, target)
            if located.state.path != path or located.guard.expected_content_hash != guard.expected_content_hash:
                raise OpError("UNIT_REPAIR_INVALID", "choose a current unit on the same page")
            old = located.state.document.resolve_fragment(subject.fragment)
            if old.unit is not None or old.status == "ambiguous":
                raise OpError("REVIEW_ITEM_CHANGED", "that unit name no longer needs this repair")
            unit = located.unit
            logical = unit.form == "compact" or unit.anchor is None or prior is not None or not markdown_regions.is_block_name(name)
            changed = _body_with_name(raw, unit, name, logical=logical)
            if logical and unit.unit_ref:
                landing = unit_anchors.AnchorLanding.proposed(
                    unit.unit_ref, path, name, located.state.parent_ref, require_projected=False,
                    semantic_fingerprint=unit.fingerprint if unit.anchor is None else None,
                )
                bound = prior
                if unit.anchor is not None:
                    locators = {(path, unit.anchor, parent_ref), (path, unit.anchor, None)}
                    existing = relationships.identities_at(snapshot.connection, locators)
                    current = existing.get((path, unit.anchor, parent_ref)) or existing.get((path, unit.anchor, None))
                    if current is not None:
                        if prior is not None:
                            raise OpError(
                                "UNIT_REPAIR_TARGET_NAMED", "choose a unit without a separate stored identity",
                            )
                        bound = current
                if bound is not None:
                    # Keep the ID and bind it to the current parent, even after a page ID backfill.
                    identity = replace(landing.identity, id=bound.id)
                    previous = bound if bound.locator != identity.locator else None
                    landing = replace(landing, identity=identity, previous=previous)
    probe = vault.PlannedWrite(root / path, changed, guard=guard)
    vault._validate_batch_write_access(root, (probe,))
    if choice == "retire":
        if plan is not None and plan.change is not None:
            vault.batch_atomic_write(
                (), vault_root=root, required_guards=(guard,),
                _relationship_change=plan.change,
                _store_expectations={path: store_guard},
            )
        review_state.apply_for_item(root, item, action="dismiss", review_id=item.item_id,
                                    why=f"handled: {why.strip()}")
    else:
        if landing is not None and landing.previous is not None:
            intent = json.dumps([landing.previous.locator, landing.identity.locator, landing.identity.id])
            plan = StoredPlan(hashlib.sha256(intent.encode()).hexdigest(), anchor_landings=(landing,))
        preflight = semantic_writes.preflight_existing(
            root, path=path, after_source=changed, operation="edit", expected_before_hash=guard.expected_content_hash,
            relationship_plan=plan,
        )
        resolved = preflight.after.document.resolve_fragment(subject.fragment)
        if resolved.unit is None:
            raise OpError("UNIT_REPAIR_INVALID", "the chosen unit does not keep that block name")
        preflight = replace(
            preflight, store_expectations={path: store_guard}, anchor_landings=(landing,) if landing else (),
        )
        semantic_writes.commit_existing(root, preflight=preflight, history_reason=why)
    return {"ref": item.ref, "path": path, "choice": choice, "resolved": True}
