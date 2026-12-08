"""A live page whose lifecycle slot binds neither its bytes nor the slot's own sides takes edits again.

OpenSpec name-every-failed-save. The case names the failure only it catches.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from test_relocation_lifecycle import _edit, _note, _slot_state

from evermatter import edit as edit_module
from evermatter import relation_review, semantic_contract
from evermatter import vault as vault_module
from evermatter.vault import content_hash


def test_an_edit_of_a_live_page_replaces_a_slot_that_matches_neither_side(vault: Path) -> None:
    """Defect: a background writer rewrote a page without its slot, and from then every edit and observe of that
    page refused `LIFECYCLE_TRANSITION_STALE` at commit, although its preview passed."""
    rel, identity = _note(
        vault, "Stale slot", "Retries stay bounded under load.",
        relation_disposition="reviewed_none", relation_review_reason="Nothing in the vault fits",
    )
    _edit(vault, rel, "Keep retries", "Hold retries")
    page = vault / rel
    page.write_text(page.read_text(encoding="utf-8").replace("Hold retries", "Cap retries"), encoding="utf-8")
    assert _slot_state(vault, identity, rel) == "stale"
    reword = {"path": rel, "why": "reword", "old_string": "Cap retries", "new_string": "Bound retries"}

    preview = edit_module.edit(vault, validate_only=True, **reword)
    edit_module.edit(vault, **reword)

    assert preview is not None
    text = page.read_text(encoding="utf-8")
    assert "Bound retries" in text
    assert _slot_state(vault, identity, rel) == "committed"
    assert relation_review.load_lifecycle_prepared(vault, identity).after_source_hash == content_hash(text)


def test_a_trashed_page_whose_slot_matches_neither_side_still_refuses_stale(vault: Path) -> None:
    """A trashed page keeps the stale refusal: reconcile owns its trash proof, so no transition replaces the slot."""
    rel, identity = _note(
        vault, "Trashed stale slot", "Retries stay bounded under load.",
        relation_disposition="reviewed_none", relation_review_reason="Nothing in the vault fits",
    )
    _edit(vault, rel, "Keep retries", "Hold retries")
    existing = relation_review.load_lifecycle_prepared(vault, identity)
    assert existing is not None
    trash_rel = "Knowledge Base/_trash/2026-07-15/trashed-stale-slot.md"
    text = "# Trashed stale slot\n\nBytes neither side holds.\n"
    target = vault / trash_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    current = relation_review.LifecyclePrimaryBinding(
        trash_rel, content_hash(text), semantic_contract.review_content_fingerprint(identity, text),
    )
    assert relation_review.lifecycle_prepared_state(existing, current) == "stale"
    transition = replace(
        existing,
        transition_id="00000000-0000-4000-8000-000000000999",
        before_path=trash_rel,
        before_source_hash=current.source_hash,
        after_path=trash_rel,
        after_source_hash="1" * 64,
        after_fingerprint="2" * 64,
        decision_reference=None,
        decision_bytes_hash=None,
    )

    with pytest.raises(relation_review.RelationReviewError) as refused:
        relation_review.plan_lifecycle_transition(vault, decision=None, prepared=transition, current=current)

    assert refused.value.code == "LIFECYCLE_TRANSITION_STALE"


def test_a_trash_proof_that_does_not_bind_the_stale_slot_refuses_mismatch(vault: Path) -> None:
    """A proof can be exact for the recovery and still not prove the stale slot committed."""
    rel, identity = _note(
        vault, "Mismatched trash proof", "Retries stay bounded under load.",
        relation_disposition="reviewed_none", relation_review_reason="Nothing in the vault fits",
    )
    _edit(vault, rel, "Keep retries", "Hold retries")
    existing = relation_review.load_lifecycle_prepared(vault, identity)
    assert existing is not None
    text = (vault / rel).read_text(encoding="utf-8")
    trash_rel = "Knowledge Base/_trash/2026-07-15/mismatched-trash-proof.md"
    current = relation_review.LifecyclePrimaryBinding(
        trash_rel, content_hash(text), semantic_contract.review_content_fingerprint(identity, text),
    )
    assert relation_review.lifecycle_prepared_state(existing, current) == "stale"
    other_original = "Knowledge Base/Notes/Insights/other-original.md"
    sidecar = json.dumps(
        {"original_path": other_original, "frontmatter_snapshot": {"evermatter_id": identity}},
        separators=(",", ":"),
    )

    def guard(target: str, guarded_text: str) -> vault_module.PathGuard:
        return vault_module.PathGuard(
            target=target, ancestors=(), missing_parents=(), leaf_identity=None,
            leaf_policy="content", expected_content_hash=content_hash(guarded_text),
        )

    proof = relation_review.LifecycleTrashProof(
        page_identity=identity,
        original_path=other_original,
        trash_path=trash_rel,
        source_hash=current.source_hash,
        review_fingerprint=current.review_fingerprint,
        source_guard=guard(trash_rel, text),
        sidecar_source=sidecar,
        sidecar_guard=guard(f"{trash_rel}.meta.json", sidecar),
        live_owner_paths=(),
    )
    transition = replace(
        existing,
        transition_id="00000000-0000-4000-8000-000000000998",
        operation="recover",
        before_path=trash_rel,
        before_source_hash=current.source_hash,
        after_path=rel,
        after_source_hash=existing.after_source_hash,
        after_fingerprint=existing.after_fingerprint,
        decision_reference=None,
        decision_bytes_hash=None,
    )

    with pytest.raises(relation_review.RelationReviewError) as refused:
        relation_review.plan_lifecycle_transition(
            vault, decision=None, prepared=transition, current=current, trashed_committed=proof,
        )

    assert refused.value.code == "LIFECYCLE_TRANSITION_MISMATCH"
