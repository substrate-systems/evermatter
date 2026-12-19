"""The graph state that a store-mode vault reports (OpenSpec make-vault-store-canonical, task 3.2).

Migration leaves file mode's graph epoch where it was, and nothing in store mode advances it. Each
case plants file mode's graph debt on a migrated vault, a checkpoint that its sidecar never
acknowledged and the repair that it queued, and then reads what a reader reports or gates on.
"""

from __future__ import annotations

import json
import sqlite3
import threading

import pytest
import test_vault_store_read_write as read_write
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, vault  # noqa: F401

from evermatter import __main__ as cli
from evermatter import (
    deferred_index,
    doctor,
    epistemic_graph,
    graph_sync,
    index_sync,
    lexstore,
    reconcile,
    resource_status,
    server_runtime,
    state_migration,
    state_paths,
    vocabulary_delivery,
    writer_lease,
)
from evermatter.collection_store import connection
from evermatter.vault_store import graph_state, mode, read, rederive

stored = read_write.stored


def leave_file_modes_graph_debt(root):
    """The epoch a pre-migration write left: an unacknowledged checkpoint and its queued repair.

    It issues the generation above the floor and the acknowledgement that the file-mode phase left.
    """
    _state, acknowledged = graph_sync.acknowledgement_state(root)
    floor = graph_sync.read_floor(root)
    generation = 1 + max(floor.generation if floor else 0, acknowledged.generation if acknowledged else 0)
    graph_sync._write_floor(root, graph_sync.GraphSyncGenerationFloor.create(generation))
    graph_sync._write_checkpoint(
        root,
        graph_sync.GraphSyncCheckpoint.create(
            generation=generation,
            mutation_id="a1b2c3d4e5f6a7b8c9d0e1f2",
            paths=((ALPHA, "0" * 64),),
            created_paths=(ALPHA,),
        ),
    )
    deferred_index.add_graph(root, [ALPHA], generation=generation)
    assert graph_sync.status(root)["state"] == "recovery_required"


def test_doctor_reports_the_stores_graph_revision_not_file_modes_generation(stored):
    """Defect: a store-mode vault reads `recovery_required at generation 1` from the frozen epoch."""
    leave_file_modes_graph_debt(stored)

    check = doctor._check_graph_sync_state(stored)

    assert check.status == "pass"
    assert f"store revision {read.current_revision(stored)}" in check.message
    assert "generation" not in check.message


def test_doctor_and_status_report_a_store_mode_vault_from_the_store_not_file_modes_queue(stored):
    """Defect: file mode's deferred queue stays after migration and nothing drains it, so doctor warns of a
    backlog for good with a remedy (`evermatter index`) that the CLI fence refuses, its lexical check counts the
    frozen sidecar's pages, and `status` reports a queue that never runs."""
    deferred_index.add_full(stored, [f"Knowledge Base/deferred/{i}.md" for i in range(40)])
    with read.snapshot(stored) as view:
        pages = lexstore.lexical_source(view.connection, "pages")
        stored_pages = view.connection.execute(f"SELECT COUNT(*) FROM {pages}").fetchone()[0]

    backlog = doctor._check_deferred_index_backlog(stored)
    lexical = doctor._check_lexical(stored)
    queue = resource_status.collect(stored)["deferred_work"]

    assert backlog.status == "pass"
    assert "evermatter index" not in f"{backlog.message} {backlog.remediation or ''}"
    assert lexical.status == "pass"
    assert f"{stored_pages} pages indexed" in lexical.message
    assert queue["state"] == "not_applicable"


@pytest.mark.parametrize("damage", ["corrupt", "newer"])
def test_status_and_doctor_report_a_store_that_cannot_be_read_as_unknown_not_a_crash(
    stored, monkeypatch, capsys, damage
):
    """Defect: `evermatter status --vault` raised on a store-mode vault whose store cannot be read, where it
    reported the mode as unknown, and the doctor's store checks raised with it."""
    error = (
        sqlite3.DatabaseError("file is not a database")
        if damage == "corrupt"
        else connection.CollectionStoreError("COLLECTION_STORE_SCHEMA_NEWER", "newer")
    )

    def unreadable(*_args):
        raise error

    mode.forget_read_mode(stored)
    monkeypatch.setattr(mode, "_stored_row", unreadable)
    monkeypatch.setenv("EVERMATTER_DISABLE_EVENT_INDEXES", "1")  # the write-path check reads the queue only then
    reason = getattr(error, "code", type(error).__name__)

    capsys.readouterr()  # the migration that built the fixture printed its own result
    assert cli._dispatch_main(["status", "--vault", str(stored), "--json"]) == 0
    status = json.loads(capsys.readouterr().out)

    assert (status["vault_store"]["mode"], status["vault_store"]["unreadable"]) == ("unknown", reason)
    assert status["deferred_work"]["state"] == "unknown" and reason in status["deferred_work"]["reason"]
    for check in (
        doctor._check_lexical(stored),
        doctor._check_deferred_index_backlog(stored),
        doctor._check_write_path_env_flags(stored),
    ):
        assert check.status == "warn"


def start_a_registry_pass(root):
    """A governed overlay commit that the registry pass has not yet re-derived the rows for."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            tx.execute(
                "INSERT INTO store_meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (rederive.OVERLAY_REVISION, str(read.current_revision(root) + 1)),
            )


def test_doctor_warns_and_the_lease_status_agrees_while_a_registry_pass_re_derives_the_rows(stored):
    """Defect: doctor passes the graph while a schema pass still re-derives its rows, and the lease status
    reports the same graph as `not_applicable`: two words for one state, and a pass that nothing shows."""
    assert doctor._check_graph_sync_state(stored).status == "pass"
    assert writer_lease.coordination_status(stored)["graph_sync"]["state"] == rederive.CURRENT

    start_a_registry_pass(stored)

    check = doctor._check_graph_sync_state(stored)
    assert check.status == "warn"
    assert check.details["state"] == rederive.REBUILDING
    assert writer_lease.coordination_status(stored)["graph_sync"]["state"] == rederive.REBUILDING


@pytest.mark.parametrize("failure", ["sqlite", "store", "manifest"])
def test_the_store_graph_reports_an_unknown_state_when_its_read_fails(stored, monkeypatch, failure):
    """Defect: a snapshot that raises, or an unreadable manifest, escapes both doctor graph checks, and a busy
    or newer store reads `unavailable` in doctor where the lease status says `unknown`."""
    if failure == "manifest":
        (state_paths.vault_state_dir(stored) / state_migration.MANIFEST_NAME).write_bytes(b"{not json")
    else:
        error = (
            sqlite3.DatabaseError("torn")
            if failure == "sqlite"
            else connection.CollectionStoreError("COLLECTION_STORE_BUSY", "busy")
        )

        def failing(_root):
            raise error

        monkeypatch.setattr(read, "readiness", failing)

    graph = graph_state.read(stored)
    check = doctor._check_graph_sync_state(stored)

    assert (graph.current, graph.state) == (False, "unknown")
    assert check.status == "fail"
    assert check.details["state"] == "unknown"
    if failure != "manifest":  # the lease status reads the manifest outside its guard
        assert writer_lease.coordination_status(stored)["graph_sync"]["state"] == "unknown"


def test_doctor_names_no_graph_recovery_for_a_store_mode_vault(stored):
    """Defect: a store-mode vault warns that graph recovery is pending, and then fails after the bound."""
    leave_file_modes_graph_debt(stored)

    check = doctor.check_graph_recovery_age(stored)

    assert check.status == "pass"
    assert "store mode" in check.message


def test_the_vocabulary_drain_runs_in_store_mode_over_file_modes_graph_debt(stored, monkeypatch):
    """Defect: the drain waits for file mode's graph to become current, which never happens in store
    mode, and gives up without recovering any queued vocabulary job."""
    leave_file_modes_graph_debt(stored)
    passes = iter([{"processed": 1}, {"processed": 0}])
    monkeypatch.setattr(vocabulary_delivery, "recover", lambda root: next(passes))

    drained = server_runtime.drain_vocabulary_recovery(stored, threading.Event(), wait_seconds=0.3)

    assert drained == 1


def test_a_store_mode_reconcile_plan_names_no_file_mode_graph_lineage(stored):
    """Defect: a preview with `rebuild_graph` names file mode's unreadable graph lineage for quarantine,
    and the run that follows skips the graph phase and never moves it."""
    before = reconcile.reconcile(stored, dry_run=True, rebuild_graph=True).plan_id
    floor = graph_sync.floor_path(stored)
    floor.parent.mkdir(parents=True, exist_ok=True)
    floor.write_text("not a floor")
    assert graph_sync.classify_epoch(stored).kind == "unavailable"

    assert reconcile.reconcile(stored, dry_run=True, rebuild_graph=True).plan_id == before


def test_the_deferred_index_drain_leaves_a_store_mode_vaults_full_rebuild_marker_for_a_rollback(stored):
    """Defect (seen 2026-12-10): each worker start of a store-mode vault ran the whole-vault graph rebuild from
    the deferred-index drain. The rebuild could not publish, so it kept the marker, and the next start ran it
    again. The marker stays, because a rollback to file mode needs that rebuild."""
    deferred_index.mark_graph_full_rebuild(stored, generation=1)

    with epistemic_graph.observe_full_marker_dispatches() as dispatches:
        index_sync.drain_deferred_work(stored)

    assert not any(dispatch.whole_vault_attempted for dispatch in dispatches)
    assert deferred_index.graph_full_rebuild_pending(stored) == 1


def test_the_deferred_index_drain_runs_no_whole_vault_graph_pass_to_replay_a_store_mode_vaults_full_receipts(
    stored, monkeypatch
):
    """Defect: with full receipts queued and file mode's graph not current, each drain of a store-mode vault ran
    the whole-vault graph pass to bring the sidecar current before it replayed them. File mode's graph state
    stays as it was, because a rollback to file mode rebuilds the sidecar."""
    leave_file_modes_graph_debt(stored)
    # No per-path repair is queued, so only a whole-vault pass could make the graph current.
    deferred_index.clear_graph(stored)
    deferred_index.add_full(stored, [ALPHA])
    passes = []
    whole_vault_pass = epistemic_graph.EpistemicGraphIndex._rebuild_all_locked

    def recorded_pass(index):
        passes.append(index.vault_root)
        return whole_vault_pass(index)

    monkeypatch.setattr(epistemic_graph.EpistemicGraphIndex, "_rebuild_all_locked", recorded_pass)

    index_sync.drain_deferred_work(stored)

    assert passes == []
    assert graph_sync.status(stored)["state"] == "recovery_required"
