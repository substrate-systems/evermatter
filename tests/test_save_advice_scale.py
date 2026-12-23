"""A save's reply reads the Records collections it names, not every collection in the store.

Defect: a store-mode save's advice authorized every item of every Records collection one at a
time to route the page, and rebuilt the claims of every collection to compare an observation
with one collection's items, so each save's reply grew with rows and collections it never touched.
"""

from __future__ import annotations

import threading
import uuid
from collections import Counter
from contextlib import contextmanager

import pytest
from test_governance_egress import _external
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_bypass_writers import govern
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_served import claimed_work, store_thread

from evermatter import collection_claims, due_state, record_formats, semantic_writes
from evermatter.collection_store import governance, runtime
from evermatter.collection_store.preview import bound_writer
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import owner_principal, request_scope

OWNER = owner_principal(surface="mcp")
SHOWN = "Quokka census north"
WITHHELD = "Quokka census south"


@contextmanager
def counted(monkeypatch, owner, name, label):
    """Count the calls this thread makes to the real ``owner.name``, by ``label(args)``."""
    original = getattr(owner, name)
    calls: Counter = Counter()
    thread = threading.get_ident()

    def spy(*args, **kwargs):
        if threading.get_ident() == thread:
            calls[label(args)] += 1
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(owner, name, spy)
        yield calls


def append(root, collection, items):
    def write():
        writer = bound_writer(root)
        cid = writer._projection_manifest(collection).collection_id
        keys = [str(uuid.uuid4()) for _item in items]
        for key, item in zip(keys, items, strict=True):
            writer.append_record(cid, item=item, item_key=key, why="fixture")
        return {key: writer.connection.execute(
            "SELECT view_path FROM items WHERE collection_id=? AND item_key=?", (cid, key)).fetchone()[0]
            for key in keys}

    with request_scope(OWNER):
        return runtime._SERVERS[root.resolve()].call(write)


def reconcile(root, collection, keys):
    """Rebuild the projection, then wait until its row for ``collection`` holds ``keys``: deltas apply on a queue."""
    from test_collection_store_s1_gate import _until

    server = runtime._SERVERS[root.resolve()]

    def projected():
        row = ((due_state._load_shared(root) or {}).get("claims") or {}).get(collection) or {}
        return {item["key"] for item in row.get("items", [])}

    with request_scope(OWNER):
        server.call(lambda: due_state.reconcile(root))
        _until(lambda: set(keys) <= server.call(projected, read_only=True), seconds=30)


@pytest.fixture
def census(stored):  # noqa: F811
    """Work holds two census rows, and the external audience may read only one of them."""
    with store_thread(stored):
        work = claimed_work(stored)
        (shown_key, _), (withheld_key, withheld_path) = append(
            stored, work, [{"title": SHOWN}, {"title": WITHHELD}]).items()
        govern(stored, withheld_path)
        reconcile(stored, work, (shown_key, withheld_key))
        yield stored, work, shown_key, withheld_key


@pytest.mark.parametrize("principal", [OWNER, _external()], ids=["owner", "restricted"])
def test_a_save_reads_only_the_collection_its_recurrence_compares_with(census, monkeypatch, principal):
    """A strong route compares the observation with the routed collection's items, and reads no other collection."""
    root, work, shown_key, withheld_key = census

    def compare():
        with counted(monkeypatch, record_formats, "read_served_snapshot", lambda args: str(args[1].path)) as reads, \
                counted(monkeypatch, CollectionWriter, "_shown", lambda args: args[2]) as decided:
            items = due_state.visible_claim_items(root, work)
        whole = due_state._recompute_claims(root).get(work, {}).get("items", [])
        return items, whole, reads, decided

    with request_scope(principal):
        items, whole, reads, decided = runtime._SERVERS[root.resolve()].call(compare, read_only=True)

    assert items == whole
    assert dict(reads) == {work: 1}
    assert dict(decided) == {work: 1}
    keys = {item["key"] for item in items}
    assert shown_key in keys
    assert (withheld_key in keys) is (principal is OWNER)


@pytest.mark.parametrize("principal", [OWNER, _external()], ids=["owner", "restricted"])
def test_routing_a_save_decides_each_kind_of_row_once(census, monkeypatch, principal):
    """Rows the policy treats alike take one decision, so added rows of a known kind add none."""
    root, work, _shown_key, _withheld_key = census
    server = runtime._SERVERS[root.resolve()]

    def route():
        with counted(monkeypatch, governance.OperationAuthorization, "decision", lambda args: "decision") as calls:
            targets = due_state.routing_targets(root, projected=True)
        # The same route with each row decided alone, as every save decided it before.
        with monkeypatch.context() as patch:
            patch.setattr(CollectionWriter, "released_item_keys",
                          lambda writer, cid, keys, **_: writer._allowed_item_keys(cid, keys))
            each_row = due_state.routing_targets(root, projected=True)
        return targets, each_row, calls["decision"]

    def measured():
        with request_scope(principal):
            return server.call(route, read_only=True)

    # Work is the one collection both callers read, so its new rows reach both routes.
    targets, each_row, before = measured()
    reconcile(root, work, append(root, work, [{"title": f"Filler {index}"} for index in range(40)]))
    grown, grown_each_row, after = measured()

    assert targets == each_row and grown == grown_each_row
    # Fewer is fine: collections the new rows left unchanged keep their cached collection-level decisions.
    assert after <= before, (before, after)
    census_target = next(target for target in grown if target.collection == work)
    titles = census_target.natural_key_values
    assert collection_claims.normalize_text(SHOWN) in titles
    assert (collection_claims.normalize_text(WITHHELD) in titles) is (principal is OWNER)


def test_routing_a_page_decides_the_rows_of_only_the_collections_it_can_belong_to(census, monkeypatch):
    """A collection that declares nothing the page holds is never named, so its rows cost the page's save nothing."""
    root, work, _shown_key, _withheld_key = census
    server = runtime._SERVERS[root.resolve()]

    def route(facets):
        with counted(monkeypatch, CollectionWriter, "released_item_keys", lambda args: args[1]) as decided:
            routed = semantic_writes._records_routing_from_terms(root, ["quokka"], facets)
        return routed, dict(decided)

    with request_scope(OWNER):
        cid = server.call(lambda: bound_writer(root)._projection_manifest(work).collection_id, read_only=True)
        every = len(server.call(lambda: due_state.routing_targets(root, projected=True), read_only=True))
        elsewhere, none = server.call(lambda: route({"category": ["recipe"]}), read_only=True)
        routed, one = server.call(lambda: route({"category": ["finding"]}), read_only=True)

    assert every >= 1 and elsewhere is None and none == {}
    assert routed["collection"] == work and one == {cid: 1}
