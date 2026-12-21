"""A reader's open is not charged to the declared-value check's step allowance (`collection_refs`)."""

from __future__ import annotations

import pytest
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID, manifest_path, manifest_text

from evermatter import collection_refs, request_budget
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope

# A real store with enough collections that opening a reader parses more schema objects (per-collection tables,
# indexes and triggers) than the declaration check's step allowance covers.
_COLLECTIONS = 150


@pytest.fixture(scope="module")
def many_collections_store(tmp_path_factory):
    base = tmp_path_factory.mktemp("many-collections")
    root = base / "vault"
    (root / "Knowledge Base").mkdir(parents=True)
    (root / "Knowledge Base/log.md").write_text("# Existing log\n")
    path = base / "collections.sqlite"
    with connection.open_writer(path, lease_check=lambda: True) as handle, library_scope():
        writer = CollectionWriter(root, handle)
        for n in range(_COLLECTIONS):
            cid = f"{n + 1:08d}-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
            writer.create_collection(
                manifest_path().replace("Work", f"Filler {n}"),
                sqlite_text(manifest_text().replace(CID, cid).replace("title: Work", f"title: Filler {n}")),
                why="fill the store", scaffold=False,
            )
    return path


def _declaration_checkpoint() -> request_budget.ReadCheckpoint:
    """The check `collection_refs` opens its reads under, with a time budget that no run reaches."""
    return request_budget.ReadCheckpoint(
        request_budget.RequestBudget(seconds=120), bound_store_reads=True,
        store_sql_steps=collection_refs._DECLARATION_SQL_STEPS)


@pytest.mark.parametrize("open_reader", [connection.head_reader, connection.ownership_reader],
                         ids=["head-reader", "plain-reader"])
def test_opening_a_reader_in_a_store_of_many_collections_leaves_the_checks_step_allowance_whole(
        many_collections_store, open_reader):
    """Defect: the open's schema check cost more steps than the whole allowance on a store this size, so the
    first budgeted read of the declared-value check ran out and the check never refused a save."""
    check = _declaration_checkpoint()
    with request_budget.checking(check), open_reader(many_collections_store):
        check()  # raises ReadBudgetExhausted when the allowance is spent
    assert check._store_sql_steps == collection_refs._DECLARATION_SQL_STEPS


def test_the_step_allowance_still_stops_a_query_of_the_checks_own(many_collections_store):
    """The allowance stays the bound on what the check itself reads."""
    check = _declaration_checkpoint()
    with pytest.raises(request_budget.ReadBudgetExhausted), request_budget.checking(check):
        with connection.ownership_reader(many_collections_store) as reader:
            assert reader.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] > 1_400
            reader.execute(
                "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n").fetchone()
