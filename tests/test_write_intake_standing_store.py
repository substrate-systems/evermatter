"""The pass that closes a refused save whose content stands reads statements and their links from the store."""

from __future__ import annotations

from typing import Any

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401
from test_write_intake_standing import _sent_as

from evermatter import commands, observe_memory, semantic_index, write_intake_standing
from evermatter.governance import principal
from evermatter.vault_store import write


def test_statements_and_their_stored_links_are_read_from_the_store(served, writer) -> None:  # noqa: F811
    """The store keeps the links of a statement beside its page, and the earlier name of one that got an anchor."""
    path = "Knowledge Base/Notes/Observations/Ferry.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Record the ferry rules.", puts=(write.PagePut(path, (
        b"---\ntitle: Ferry\nexomem_id: 5a1c5b0e-6f0a-4b7e-9d53-2f4a7c1e8b90\ntype: insight\nstatus: active\n---\n\n# Ferry\n\n"
        b"- [rule] Check the tide.\n- [rule] Inspect the pier.\n"
        b"\n## Claim\n- category: rule\n- id: dock-old\n\nUse the west dock.\n"
        b"\n## Claim\n- category: rule\n- id: dock-current\n- relations: supersedes: [[#^dock-old]]\n"
        b"\nUse the east dock.\n")),)))

    def units() -> dict[str, str]:
        found = semantic_index.selected_parent_index_state(served, path).document.units
        return {unit.content: observe_memory.unit_id(unit) for unit in found}

    added = {"operation": "add", "path": path, "category": "rule", "kind": "claim", "content": "Moor at the west dock."}
    changed = {"operation": "update", "path": path, "category": "rule", "kind": "claim", "content": "Check the high tide.",
               "reason": "It was wrong."}
    replaced = {"operation": "supersede", "path": path, "content": "Inspect the old pier.", "reason": "It was wrong."}
    with principal.library_scope():
        changed["unit"] = units()["Check the tide."]
        replaced["unit"] = units()["Inspect the pier."]
        for save in (added, changed, replaced):
            assert not write_intake_standing.stands(served, _sent_as("observe_memory", **save))
        linked = {**added, "relations": [{"kind": "supports", "target": "[[Beta]]"}]}
        commands.op_observe_memory(served, **changed)
        # A change of the page gives a statement without an anchor another id.
        commands.op_observe_memory(served, **{**replaced, "unit": units()["Inspect the pier."]})
        commands.op_observe_memory(served, **linked)

    def stands(**leaf: Any) -> bool:
        return write_intake_standing.stands(served, _sent_as("observe_memory", **leaf))

    assert stands(**added) and stands(**linked)
    assert stands(**{**linked, "relations": [{"kind": "supports", "target": BETA}]})
    assert not stands(**{**linked, "relations": [{"kind": "supports", "target": ALPHA}]})
    assert not stands(**{**linked, "relations": [{"kind": "contradicts", "target": "[[Beta]]"}]})
    assert stands(**changed)
    assert not stands(**{**changed, "unit": replaced["unit"]})
    assert stands(**replaced)
    assert not stands(**{**replaced, "content": "Inspect the new pier."})
    assert not stands(**{**replaced, "relations": [{"kind": "supports", "target": "[[Beta]]"}]})
