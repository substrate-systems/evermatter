"""A live page whose lifecycle slot binds neither its bytes nor the slot's own sides takes edits again.

OpenSpec name-every-failed-save. The case names the failure only it catches.
"""

from __future__ import annotations

from pathlib import Path

from test_relocation_lifecycle import _edit, _note, _slot_state

from evermatter import edit as edit_module
from evermatter import relation_review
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
