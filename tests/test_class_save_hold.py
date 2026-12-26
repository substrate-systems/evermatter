"""What a record save under a class policy repeats, and what it may keep, while it holds the vault boundary."""

import pytest
from test_collection_store_writer import CID
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_record_policy_inputs import append, recorder  # noqa: F401
from test_sensitivity_lineage import FOLLOW_UP
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401

from evermatter.collection_store import history
from evermatter.governance.principal import request_scope
from evermatter.vault_store import sensitivity_lineage


def test_a_save_under_a_class_policy_verifies_its_own_event_and_no_earlier_one(writer, recorder, monkeypatch):  # noqa: F811
    """Defect: the lineage proof of the saved row dropped the proven events, so each save read the whole history."""
    result = append(writer, recorder)
    verified = []
    verify = history.verify_event
    monkeypatch.setattr(history, "verify_event",
                        lambda conn, txn, **more: (verified.append(txn["txn_id"]), verify(conn, txn, **more)))
    for count in (2, 3):
        verified.clear()
        with request_scope(recorder):
            result = writer.update_record(
                CID, item_key=FOLLOW_UP, changes={"count": count}, why="correct",
                expected_container_hash=result["after_container_hash"],
                expected_item_version=result["after_item_hash"])
        assert result["outcome"] == "committed"
        assert verified == [writer.connection.execute("SELECT MAX(txn_id) FROM txns").fetchone()[0]]


@pytest.mark.parametrize("where", ["lineage step", "beside it", "another step's end"])
def test_only_the_lineage_step_leaves_the_proven_events(writer, recorder, where):  # noqa: F811
    append(writer, recorder)
    cache = writer.handle.release_cache
    proven = cache.history.store
    assert proven[0]

    def write(tx):
        tx.execute("INSERT INTO store_meta(key, value) VALUES ('sensitivity_pages_stamp', '1') "
                   "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1")

    with writer.handle.transaction() as tx:
        cache.decisions["kept"] = object()
        if where == "lineage step":
            with cache.lineage_step():
                write(tx)
        else:
            if where == "another step's end":
                with cache.lineage_step():
                    write(tx)
            write(tx)
        cache.check()
        assert not cache.decisions, "classes may have moved, so no decision may stay"
        assert cache.history.store == (proven if where == "lineage step" else (0, None))
    assert cache.history.store == (proven if where == "lineage step" else (0, None))
    assert not cache.decisions


class _Rows:
    """A connection that counts the rows which its statements hand over, one step of the interpreter each."""

    def __init__(self, conn):
        self.conn, self.rows = conn, 0

    def execute(self, *arguments):
        cursor = self.conn.execute(*arguments)
        found = cursor.fetchall()
        self.rows += len(found)
        return self.conn.execute("SELECT value FROM json_each('[]')") if not found else _Fetched(found)


class _Fetched(list):
    def fetchone(self):
        return self[0]

    def fetchall(self):
        return list(self)


def test_the_steps_of_a_spread_do_not_grow_with_the_citers(writer, recorder):  # noqa: F811
    """A reader that is busy takes the interpreter at each step, while the save holds the vault boundary."""
    def spread(citers):
        with writer.handle.transaction() as tx:
            hub = sensitivity_lineage._item(tx, f"hub-{citers}.md")
            ids = [sensitivity_lineage._item(tx, f"citer-{citers}-{index}.md") for index in range(citers)]
            tx.executemany("INSERT INTO sensitivity_edges VALUES (?, ?, ?, ?)", [(item, hub, item, "hub") for item in ids])
            counting = _Rows(tx)
            batch = sensitivity_lineage._Batch(counting)
            counting.rows = 0
            sensitivity_lineage._spread(batch, "example", {hub})
            sensitivity_lineage._finish(batch)
            held = {item for (item,) in tx.execute("SELECT item_id FROM sensitivity_support WHERE class = 'example'")}
            raised = {item for (item,) in tx.execute("SELECT item_id FROM sensitivity_items WHERE generation > 0")}
            assert {hub, *ids} <= held and {hub, *ids} <= raised
            assert batch.changed == {hub, *ids}
        return counting.rows

    assert spread(2) == spread(300)
