"""What a record save under a class policy repeats, and what it may keep, while it holds the vault boundary."""

import json
from contextlib import contextmanager, nullcontext
from dataclasses import replace

import pytest
from test_collection_store_writer import CID
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_record_policy_inputs import append, recorder  # noqa: F401
from test_sensitivity_lineage import FOLLOW_UP
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401

from evermatter import mutation_lock, state_paths, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, history, preview, source_dependencies
from evermatter.governance import policy
from evermatter.governance.principal import request_scope
from evermatter.structured_collections import CollectionError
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


@pytest.fixture
def boundary(served, writer, monkeypatch):  # noqa: F811
    """Run `boundary.before()` between a save's preparation and its take of the boundary; list each preparation."""
    class Watch:
        @staticmethod
        def before():
            pass

        @staticmethod
        def append(who):
            with preview.preview_store(served, writer.handle) as store:
                return append(store, who)

    watch = Watch()
    watch.prepared, watch.pins = [], []
    prepare, guard = source_dependencies._prepare_record, writer_lease.LeaseManager.mutation_guard

    def pins():
        memo = state_paths.pinned_memo()
        return None if memo is None else dict(memo), policy._REQUEST_POLICIES.get()

    @contextmanager
    def guarded(*args, **kwargs):
        watch.before()
        watch.pins.append(pins())
        with guard(*args, **kwargs) as mutation:
            yield mutation
            watch.pins.append(pins())

    monkeypatch.setattr(writer_lease.LeaseManager, "mutation_guard", guarded)
    monkeypatch.setattr(source_dependencies, "_prepare_record", lambda *args: (
        watch.prepared.append("held" if mutation_lock.current_thread_holds_boundary() else "free"), prepare(*args))[1])
    return watch


def saved(writer):  # noqa: F811
    return bool(writer.connection.execute("SELECT 1 FROM items WHERE item_key=?", (FOLLOW_UP,)).fetchall())


def test_a_save_prepares_before_it_takes_the_boundary(writer, recorder, boundary):  # noqa: F811
    assert boundary.append(recorder)["outcome"] == "committed"
    assert saved(writer)
    assert boundary.prepared == ["free"]
    # The boundary itself is taken and left on live configuration, not on what the preparation keeps.
    assert boundary.pins == [({}, None), (None, None)]


def test_a_caller_with_an_authorization_session_prepares_only_under_the_boundary(
    writer, recorder, boundary, monkeypatch,  # noqa: F811
):
    """Defect: a save that waits for the boundary keeps a read transaction open on the session store."""
    monkeypatch.setattr(policy, "_holds_session_part", lambda _stamp: True)  # an enrolled vault, so a recheck exists
    with pytest.raises(CollectionError):  # a session that nothing issued has no rights
        boundary.append(replace(recorder, verified_authorization_session=object()))
    assert "free" not in boundary.prepared
    assert not saved(writer)


def test_a_save_that_no_recheck_can_prove_prepares_once(writer, recorder, boundary, monkeypatch):  # noqa: F811
    """Defect: without a class policy the save prepared before the boundary, dropped the result and prepared again."""
    monkeypatch.setattr(source_dependencies, "_record_configuration", lambda _writer: nullcontext())
    assert boundary.append(recorder)["outcome"] == "committed"
    assert boundary.prepared == ["held"]


def test_a_save_through_the_command_route_prepares_before_the_boundary_too(
    served, writer, recorder, boundary,  # noqa: F811
):
    with request_scope(recorder), preview.preview_store(served, writer.handle):
        handled, receipt = preview.dispatch(served, "records", "append", {
            "collection": CID, "item": {"title": "Harbour follow-up"}, "item_key": FOLLOW_UP, "why": "capture"})
    assert handled and receipt["outcome"] == "committed"
    assert saved(writer)
    assert boundary.prepared == ["free"]


@pytest.mark.parametrize("moved", ["store", "mutation", "time"])
def test_a_preparation_that_the_vault_overtook_is_made_again_under_the_boundary(
    served, writer, recorder, boundary, monkeypatch, moved,  # noqa: F811
):
    def before():
        if moved == "store":
            with writer.handle.transaction() as tx:
                tx.execute("INSERT INTO store_meta(key, value) VALUES ('moved', '1')")
        elif moved == "mutation":
            writer_lease._bump_commit_generation(writer_lease.active_manager().config.state_dir, served)
        else:
            monkeypatch.setattr(source_dependencies, "_AHEAD_SECONDS", -1.0)

    boundary.before = before
    assert boundary.append(recorder)["outcome"] == "committed"
    assert boundary.prepared == ["free", "held"]


def test_a_right_taken_away_after_the_preparation_saves_nothing(
    writer, recorder, boundary, tmp_path,  # noqa: F811
):
    def before():
        host = tmp_path / "host-boundary.json"
        document = json.loads(host.read_text())
        document["clients"][0].pop("writable_scope_ids", None)
        host.write_text(json.dumps(document))

    boundary.before = before
    with pytest.raises(OpError) as refused:
        boundary.append(recorder)
    assert refused.value.code == connection.BASIS_MOVED
    assert refused.value.details["committed"] is False
    assert not saved(writer)
    with pytest.raises(CollectionError) as again:
        boundary.append(recorder)
    assert again.value.code == "COLLECTION_NOT_FOUND"
    assert not saved(writer)
