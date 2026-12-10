"""Recall names a Planning row only to a reader who may read that row.

A summary collection keeps its Planning rows in the collection store and files each row's anchor under the
collection's manifest, which a restricted reader may read. A rule that withholds one row from that reader must
also keep the row's title out of the reader's recall map and out of what its turn can reach. Invented
collection and rows only.
"""

from __future__ import annotations

import json

import pytest
from test_collection_store_writer import CID, KEY, OTHER, manifest_path, manifest_text
from test_collection_store_writer import store as store  # noqa: F401
from test_due_state_bulk_carriers import _command
from test_governance_egress import EXTERNAL, _external

from evermatter import context_catalogue, lexstore, working_set_index, working_set_runtime, writer_lease
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope

WITHHELD, RELEASED = "Hidden block", "Shown block"
# Two turns reach two code paths: the recall map reads the context catalogue, a turn that names a row resolves it.
TURNS = {
    "map": "What work blocks are planned this week?",
    "named": f"What is in {WITHHELD}?",
}


def _item(title: str) -> dict:
    return {"title": title, "kind": "outcome", "status": "planned", "lifecycle": "active",
            "commitment": "committed", "horizon": "week"}


def _seed(store) -> None:
    text = manifest_text("planning").replace("strategy: markdown-items\n", "strategy: sqlite\n")
    store.create_collection(manifest_path("planning"), text, why="create", scaffold=False)
    store.reconcile_views()
    with preview_store(store.root, store.handle), request_scope(owner_principal()):
        for key, title in ((KEY, WITHHELD), (OTHER, RELEASED)):
            added = writer_lease.invoke_command(
                _command("plan_memory"), store.root, action="add", collection=CID,
                item=_item(title), plan_id=key, why="plan", response_detail="full")
            assert added["diagnostics"]["operational"]["status"] == "committed", added
    governance = store.root / "Knowledge Base/_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "rules").mkdir(parents=True, exist_ok=True)
    (governance / "scopes/fixture.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FA0\nname: Protected item\n"
        f"refs:\n- exomem://plan/{CID}/{KEY}\n")
    (governance / "rules/fixture.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FA1\nscope_ids:\n- 01ARZ3NDEKTSV4RRFFQ69G5FA0\n"
        f"audience: {EXTERNAL}\nceiling: 0\n")
    # What the service's background pass does: build the activation index, then the context catalogue.
    with preview_store(store.root, store.handle), request_scope(owner_principal()):
        lexstore.ensure_fresh(store.root)
        working_set_runtime.reset_caches_for_tests()
        working_set_index.WorkingSetIndex(store.root).rebuild()
        context_catalogue.ContextCatalogue(store.root).rebuild()


def _recall(store, principal, turn: str) -> dict:
    with preview_store(store.root, store.handle), request_scope(principal):
        return writer_lease.invoke_command(_command("activate_context"), store.root, turn=turn)


def _map_titles(response: dict) -> list[str]:
    return [item["title"] for item in (response.get("map") or {}).get("items", [])]


@pytest.mark.parametrize("turn", sorted(TURNS))
def test_recall_names_only_the_plan_rows_the_reader_may_read(store, turn):
    _seed(store)

    owner = _recall(store, owner_principal(), TURNS[turn])
    reader = _recall(store, _external(), TURNS[turn])

    # The owner reads both rows, so the rule is what removes one from the reader.
    assert {WITHHELD, RELEASED} <= set(_map_titles(owner))
    assert WITHHELD not in json.dumps(reader), "recall named a row that the reader may not read"
    assert RELEASED in _map_titles(reader), "recall dropped a row that the reader may read"
