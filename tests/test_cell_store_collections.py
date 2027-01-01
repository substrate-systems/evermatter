"""A Cloud cell whose Records are in files, moved or taken back by cell-init, then served as the cell serves it.

A move puts the collections in the store before the pages. Each test asks the served cell for its rows after the
step that left it in file mode with a store (make-vault-store-canonical, hosted-tenant-cell).
"""

from __future__ import annotations

import errno
import multiprocessing
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

import pytest
from hard_kill import KILLED, kill_self
from record_fixtures import ledger_item
from test_cell_store import CELL, FIRST, SECOND, SHIPPED, forget_lease, step
from test_collection_store_migration import LEDGER_ID, legacy_vault
from test_collection_store_service import (
    DAILY,
    DAILY_PATH,
    DAILY_TEXT,
    Service,
    append_once_served,
    call,
    store_meta,
)
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import build_indexes
from test_vault_store_rollback_stops import compactions, later_writes

from evermatter import (
    cell_backup_store,
    cell_store,
    embedded_lease,
    epistemic_graph,
    lexstore,
    vault,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import (
    admission,
    authority,
    capability,
    connection,
    custody,
    replica,
    runtime,
    schema,
    takeover,
)
from evermatter.governance.principal import library_scope
from evermatter.vault_store import availability, default_migration, marker, mode, rollback

ALPHA = "Knowledge Base/Notes/Alpha.md"


@pytest.fixture
def cell(tmp_path, monkeypatch):
    """A file-mode Cloud cell with its Records in files, and the capabilities that this build ships."""
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", CELL)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", "3")
    monkeypatch.delenv(custody.SYNC_ROOTS_ENV, raising=False)
    monkeypatch.setattr("evermatter.records._capture_sweep_carrier", lambda *a, **kw: None)
    monkeypatch.setattr("evermatter.records._due_state_carrier", lambda *a, **kw: None)
    monkeypatch.setattr(capability, "RELEASED", SHIPPED)
    _own_process(monkeypatch)
    host = tmp_path / "host"
    host.mkdir()
    with library_scope():
        root = legacy_vault(tmp_path / "vault")
        (root / ALPHA).parent.mkdir(parents=True, exist_ok=True)
        (root / ALPHA).write_text("---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\nBody.\n")
        build_indexes(root)
        yield root, host


@contextmanager
def _pages_stay_in_files(root: Path):
    """Within this block a move takes the collections and then refuses the pages, for a word index row that its
    unchanged file does not give. The checks before a move do not read the rows, so they pass."""
    def title(value: str) -> None:
        with closing(sqlite3.connect(lexstore.lexical_path(root))) as index, index:
            assert index.execute("UPDATE pages SET title = ? WHERE path = ?", (value, ALPHA)).rowcount == 1

    title("Another title")
    try:
        yield
    finally:
        title("Alpha")


def _own_process(monkeypatch) -> None:
    """Drop what an earlier step's coordinator left, as a new process of the cell starts."""
    monkeypatch.setattr(embedded_lease, "_EMBEDDED", None)
    forget_lease(monkeypatch)


def served(root: Path, monkeypatch, *, save: str | None = None, held: bool = False) -> set[str]:
    """The slugs of the ledger's rows from a serving process that starts as `server_runtime` starts it."""
    _own_process(monkeypatch)
    cell_store.embed_for_serving(root)
    return served_now(root, save=save, held=held)


def served_now(root: Path, *, save: str | None = None, held: bool = False) -> set[str]:
    """`served` in the process as it is, after its coordinator started. With `held`, kept copies hold the store's
    publication, which a service reports when it stops."""
    availability.require_servable(root)
    service = Service(root, writer_lease.start_server_lifecycle())
    runtime.serve(root, service.manager)
    try:
        if save is not None:
            append_once_served(root, LEDGER_ID, why="A save on a served cell", item=ledger_item(slug=save))
        rows = call(root, "record_memory", action="query", collection=LEDGER_ID)["rows"]
        return {row["slug"] for row in rows}
    finally:
        with pytest.raises((OpError, connection.CollectionStoreError)) if held else nullcontext():
            service.stop()


def test_a_cell_without_a_store_runs_no_coordinator(cell, monkeypatch):
    """Defect: every file-mode cell gets a lease that it never needed."""
    root, _host = cell
    assert not embedded_lease.holds_store(root)
    assert embedded_lease.embed_for_store("serve", root) is None
    assert not connection.store_path(root).exists()


def test_a_move_that_refuses_after_the_collections_leaves_every_row_served(cell, monkeypatch):
    """Defect: the pages stay in files, the collections do not, and the owner loses sight of all Records."""
    root, host = cell
    before = served(root, monkeypatch)
    assert before
    with _pages_stay_in_files(root):
        block = step(root, host, f"migrate:{FIRST}", monkeypatch)

    assert block["mode"] == mode.FILE_MODE and block["last_outcome"] != cell_store.MIGRATED
    assert embedded_lease.holds_store(root), "the collections moved, so this is the state under test"
    assert served(root, monkeypatch, save="after-the-refusal") == before | {"after-the-refusal"}


def test_a_move_refuses_two_names_that_differ_only_by_case_before_it_takes_the_collections(cell, monkeypatch):
    """Defect: the pages could not move, and the collections were already in the store when the move said so."""
    root, host = cell
    before = served(root, monkeypatch)
    (root / ALPHA).with_name("alpha.md").write_text("# Twin\n")

    block = step(root, host, f"migrate:{FIRST}", monkeypatch)

    assert block["mode"] == mode.FILE_MODE and block["last_outcome"] != cell_store.MIGRATED
    assert not embedded_lease.holds_store(root)
    assert served(root, monkeypatch, save="after-the-refusal") == before | {"after-the-refusal"}


def _move_and_die(environment: dict, released: frozenset, root: str, host: str) -> None:
    os.environ.clear()
    os.environ.update(environment)
    capability.RELEASED = released
    default_migration.vault_migrate.apply_route = lambda *args, **kwargs: kill_self()
    with library_scope():
        cell_store.run_in_cell(Path(root), host_root=Path(host), key=f"migrate:{FIRST}")


def test_a_kill_between_the_collections_and_the_pages_leaves_every_row_served(cell, monkeypatch):
    """Defect: as above, after a kill; and the next start with no key does not open the store."""
    root, host = cell
    before = served(root, monkeypatch)
    _own_process(monkeypatch)
    child = multiprocessing.get_context("spawn").Process(
        target=_move_and_die, args=(dict(os.environ), SHIPPED, str(root), str(host)))
    child.start()
    child.join(300)
    assert child.exitcode not in (0, None)

    block = step(root, host, None, monkeypatch)

    assert block["mode"] == mode.FILE_MODE and block["last_outcome"] == cell_store.INTERRUPTED
    assert served(root, monkeypatch) == before


def test_a_rollback_keeps_every_row_with_those_saved_in_store_mode(cell, monkeypatch):
    """Defect: the way back returns the pages, reports success and takes Records away."""
    root, host = cell
    before = served(root, monkeypatch)
    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["last_outcome"] == cell_store.MIGRATED
    assert served(root, monkeypatch, save="in-the-store") == before | {"in-the-store"}

    assert step(root, host, f"rollback:{SECOND}", monkeypatch) == {
        "mode": mode.FILE_MODE, "last_outcome": cell_store.ROLLED_BACK}

    everything = before | {"in-the-store", "after-the-way-back"}
    assert served(root, monkeypatch, save="after-the-way-back") == everything


def test_a_collection_created_after_the_way_back_is_backed_up_and_moves_again(cell, monkeypatch):
    """Defect: a rolled back cell takes a new collection into its store, and a backup or the next move leaves it out."""
    root, host = cell
    state = host / ".local/state/evermatter/state"
    state.parent.mkdir(parents=True)
    Path(os.environ["EVERMATTER_STATE_ROOT"]).rename(state)
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state))
    monkeypatch.setenv("EVERMATTER_CLOUD_STORE_BACKUP_CHECKS", "1")

    def daily(*, create: bool = False) -> list[str]:
        _own_process(monkeypatch)
        cell_store.embed_for_serving(root)
        availability.require_servable(root)
        service = Service(root, writer_lease.start_server_lifecycle())
        runtime.serve(root, service.manager)
        try:
            if create:
                call(root, "record_memory", action="create", manifest_path=DAILY_PATH, manifest_text=DAILY_TEXT,
                     why="a new list after the way back", idempotency_key="after-the-way-back")
                append_once_served(root, DAILY, why="its first row", item={"title": "Daily row"})
            return [row["title"] for row in call(root, "record_memory", action="query", collection=DAILY)["rows"]]
        finally:
            service.stop()

    before = served(root, monkeypatch)
    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["last_outcome"] == cell_store.MIGRATED
    assert step(root, host, f"rollback:{SECOND}", monkeypatch)["last_outcome"] == cell_store.ROLLED_BACK
    assert daily(create=True) == ["Daily row"]

    # What a backup of this cell holds, read from a copy of the volume.
    store = connection.store_path(root)
    assert str(store) in cell_backup_store.members(root.parent, root)
    copy = root.parent.with_name(f"{root.parent.name}-copy")
    shutil.copytree(root.parent, copy, symlinks=True)
    cell_backup_store.check_restore(copy, root)
    with closing(sqlite3.connect(copy / store.relative_to(root.parent))) as restored:
        assert restored.execute("SELECT count(*) FROM items WHERE collection_id = ?", (DAILY,)).fetchone() == (1,)

    block = step(root, host, "migrate:89ab4567", monkeypatch)
    assert (block["mode"], block["last_outcome"]) == (mode.STORE_MODE, cell_store.MIGRATED)
    assert daily() == ["Daily row"]
    assert served(root, monkeypatch) == before


def test_a_cell_does_not_compact_its_store_again_after_its_rollback(cell, monkeypatch):
    """A cell that copies its whole store at each start, because later saves of its Records free pages."""
    root, host = cell
    step(root, host, f"migrate:{FIRST}", monkeypatch)
    assert step(root, host, f"rollback:{SECOND}", monkeypatch)["last_outcome"] == cell_store.ROLLED_BACK
    assert "later" in served(root, monkeypatch, save="later")
    later_writes(root, take=False)

    ran = compactions(monkeypatch)
    assert step(root, host, None, monkeypatch)["mode"] == mode.FILE_MODE
    assert ran == []


def test_a_build_without_the_release_still_takes_a_moved_cell_back(cell, monkeypatch):
    """Defect: withdrawing the switch leaves a moved cell with no way back, and uses up the key."""
    root, host = cell
    step(root, host, f"migrate:{FIRST}", monkeypatch)
    monkeypatch.setattr(capability, "RELEASED", SHIPPED - {capability.VAULT_STORE_CLOUD_V1})
    assert step(root, host, f"rollback:{SECOND}", monkeypatch)["last_outcome"] == cell_store.ROLLED_BACK


def _damage(root: Path, what: str) -> None:
    store, leases = connection.store_path(root), embedded_lease.database_path(root)
    marker = authority.marker_path(root)
    if what == "the store is no database":
        store.write_bytes(b"not a database " * 500)
    elif what == "the store is empty":
        store.write_bytes(b"")
    elif what == "the store is damaged inside":
        body = bytearray(store.read_bytes())
        body[8192:-4096] = os.urandom(len(body) - 12288)
        store.write_bytes(body)
    elif what == "the store cannot be written":
        store.chmod(0o400)
    elif what == "the store has a newer schema":
        with closing(sqlite3.connect(store)) as db, db:
            assert db.execute("UPDATE store_meta SET value = '999' WHERE key = ?", (schema.META_SCHEMA_VERSION,)).rowcount == 1
    elif what == "the lease database is damaged":
        leases.write_bytes(b"not a database " * 500)
    else:
        marker.unlink()
        marker.mkdir()


@pytest.mark.parametrize("what", [
    "the store is no database", "the store is empty", "the store is damaged inside", "the store cannot be written",
    "the store has a newer schema", "the lease database is damaged", "the marker is a folder",
])
def test_a_file_mode_cell_serves_its_pages_whatever_its_collection_store_does(cell, monkeypatch, what):
    """Defect: a damaged collection store keeps a cell down, or refuses its saves, although its pages are in files."""
    root, host = cell
    with _pages_stay_in_files(root):
        step(root, host, f"migrate:{FIRST}", monkeypatch)
    for suffix in ("-wal", "-shm"):
        Path(f"{connection.store_path(root)}{suffix}").unlink(missing_ok=True)
    _damage(root, what)

    _own_process(monkeypatch)
    assert step(root, host, None, monkeypatch)["mode"] == mode.FILE_MODE
    _own_process(monkeypatch)
    cell_store.embed_for_serving(root)
    availability.require_servable(root)
    shown = cell_store.readiness_block(root)
    if what == "the lease database is damaged":  # the start makes a new one, so the collections answer
        assert "collections" not in shown
        assert "after" in served_now(root, save="after")
    else:
        assert shown["collections"] == "refused" and shown["collections_code"]
    if what == "the marker is a folder":
        return  # a marker that is no file refuses saves in every release: the vault's own check, not the cell's start
    call(root, "edit_memory", path=ALPHA, why="A save beside a damaged store",
         operation={"kind": "replace_string", "old_string": "Body.", "new_string": "Body, saved."})
    assert "Body, saved." in (root / ALPHA).read_text()


def test_one_slow_answer_at_the_start_does_not_leave_the_store_unserved(cell, monkeypatch):
    """Defect: the start asked the cell's coordinator once more before it served the store, and one failed answer
    left the tenant without Records until a restart."""
    root, host = cell
    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["last_outcome"] == cell_store.MIGRATED
    _own_process(monkeypatch)
    cell_store.embed_for_serving(root)
    availability.require_servable(root)

    def slow(self, *args, **kwargs):
        raise OpError("WRITER_COORDINATOR_UNAVAILABLE", "timed out")

    monkeypatch.setattr(writer_lease.LeaseCoordinatorClient, "shared_state", slow)
    manager = writer_lease.start_server_lifecycle()
    try:
        assert runtime.served(root)
    finally:
        manager.close()


def test_a_store_that_another_process_holds_at_the_start_is_served_afterwards(cell, monkeypatch):
    """Defect: a serving process that starts beside an export Job gives up its records until the next restart."""
    root, host = cell
    with _pages_stay_in_files(root):
        step(root, host, f"migrate:{FIRST}", monkeypatch)

    def held(*args, **kwargs):
        raise OpError("WRITER_LEASE_REQUIRED", "another process holds the lease")

    _own_process(monkeypatch)
    with monkeypatch.context() as beside:
        beside.setattr(cell_store, "_open_store", held)
        cell_store.embed_for_serving(root)
    assert served_now(root, save="after") >= {"after"}


@pytest.mark.parametrize(("ends_in", "waits"), [(20, True), (86400, False)])
def test_only_a_lease_that_a_live_process_can_hold_stops_the_page_saves(cell, monkeypatch, caplog, ends_in, waits):
    """Defect: a clock that was set back leaves a lease of a day, and a file-mode cell saves no page until it ends."""
    root, host = cell
    with _pages_stay_in_files(root):
        step(root, host, f"migrate:{FIRST}", monkeypatch)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_TTL", "30")
    with closing(sqlite3.connect(embedded_lease.database_path(root))) as db, db:
        assert db.execute("UPDATE leases SET holder = 'another process', expires_at = ?",
                          (time.time() + ends_in,)).rowcount == 1

    _own_process(monkeypatch)
    cell_store.embed_for_serving(root)

    assert (embedded_lease._EMBEDDED is not None) is waits
    if not waits:
        call(root, "edit_memory", path=ALPHA, why="A save beside a lease that no process holds",
             operation={"kind": "replace_string", "old_string": "Body.", "new_string": "Body, saved."})
        assert "Body, saved." in (root / ALPHA).read_text()


def _die_in_the_collections_step(environment: dict, root: str, host: str, name: str, when: str) -> None:
    """A cell-init that the system kills in the collections step of a move, before or after ``name``."""
    os.environ.clear()
    os.environ.update(environment)
    from evermatter import records

    records._capture_sweep_carrier = records._due_state_carrier = lambda *a, **kw: None
    capability.RELEASED = SHIPPED
    whole = getattr(admission, name)

    def fatal(*args, **kwargs):
        if when == "after":
            whole(*args, **kwargs)
        kill_self()

    setattr(admission, name, fatal)
    cell_store.run_in_cell(Path(root), host_root=Path(host), key=f"migrate:{FIRST}")


@pytest.mark.parametrize("next_key", [None, "retry"])
@pytest.mark.parametrize(("name", "when"), [
    ("_resume_locked", "before"), ("_store_fence", "after"), ("_install_marker", "before"), ("_install_marker", "after"),
])
def test_a_move_killed_inside_its_collections_step_keeps_the_records_and_can_be_retried(
    cell, monkeypatch, name, when, next_key,
):
    """Defect: the published store counted every collection as stored, so no start and no retry finished the step,
    and the cell refused its Records for good."""
    root, host = cell
    before = served(root, monkeypatch)
    _own_process(monkeypatch)
    child = multiprocessing.get_context("spawn").Process(
        target=_die_in_the_collections_step, args=(dict(os.environ), str(root), str(host), name, when))
    child.start()
    child.join(300)
    assert child.exitcode == KILLED
    assert store_meta(root)[authority.PENDING_CREATE], "the kill came too late to prove anything"

    if next_key is None:
        report = step(root, host, None, monkeypatch)
        assert (report["mode"], report["last_outcome"]) == (mode.FILE_MODE, cell_store.INTERRUPTED)
        assert served(root, monkeypatch, save="after-the-kill") == before | {"after-the-kill"}
        before |= {"after-the-kill"}
    retry_after = cell_store.readiness_block(root)["retry_after"]
    moved = step(root, host, f"migrate:{retry_after}:{SECOND}", monkeypatch)
    assert moved == {"mode": mode.STORE_MODE, "last_outcome": cell_store.MIGRATED}
    assert served(root, monkeypatch) == before


@pytest.mark.parametrize("lasts", [False, True])
def test_a_move_whose_copy_fails_keeps_the_records_as_soon_as_the_disk_allows(cell, monkeypatch, caplog, lasts):
    """Defect: one full disk while the copy was written locked the Records, without any kill."""
    root, host = cell
    before = served(root, monkeypatch)
    publish, failed = admission._publish_current_epoch, []

    def full(*args, **kwargs):
        if lasts or not failed:
            failed.append(1)
            raise OSError(errno.ENOSPC, "No space left on device")
        return publish(*args, **kwargs)

    monkeypatch.setattr(admission, "_publish_current_epoch", full)
    report = step(root, host, f"migrate:{FIRST}", monkeypatch)
    assert report["mode"] == mode.FILE_MODE and report["last_outcome"] not in (None, cell_store.MIGRATED)
    unfinished = [record for record in caplog.records
                  if getattr(record, "event", None) == "cell_store_import_unfinished"]
    assert bool(unfinished) is lasts
    refused = {"collections": "refused", "collections_code": takeover.SYNC_PENDING}
    assert {key: report[key] for key in refused if key in report} == (refused if lasts else {})
    if lasts:
        for _ in range(3):  # each start tries again, however often it failed before
            assert refused.items() <= step(root, host, None, monkeypatch).items()
    monkeypatch.setattr(admission, "_publish_current_epoch", publish)
    if lasts:
        assert "collections" not in step(root, host, None, monkeypatch)

    assert served(root, monkeypatch, save="after-the-room") == before | {"after-the-room"}
    moved = step(root, host, f"migrate:{report['retry_after']}:{SECOND}", monkeypatch)
    assert moved == {"mode": mode.STORE_MODE, "last_outcome": cell_store.MIGRATED}
    assert served(root, monkeypatch) == before | {"after-the-room"}


def test_a_key_reports_no_unfinished_create_where_there_is_none(cell, caplog):
    """Defect: every first key of a cell logs a create that it could not finish."""
    root, _host = cell
    cell_store._finish_pending_create(root)
    assert not [record for record in caplog.records if getattr(record, "event", None) == "cell_store_create_unfinished"]


def _create_and_die(environment: dict, root: str, where: str) -> None:
    """A serving process that ends while it creates a collection: before the copy, or before the marker names it."""
    os.environ.clear()
    os.environ.update(environment)
    capability.RELEASED = SHIPPED
    with library_scope():
        cell_store.embed_for_serving(Path(root))
        service = Service(Path(root), writer_lease.start_server_lifecycle())
        runtime.serve(Path(root), service.manager)
        setattr(admission, where, lambda *args, **kwargs: kill_self())
        call(Path(root), "record_memory", action="create", manifest_path=DAILY_PATH, manifest_text=DAILY_TEXT,
             why="a create that its process does not survive", idempotency_key="unfinished")


def _leave_a_create(root: Path, host: Path, monkeypatch, layout: str, where: str = "_finish_routine") -> None:
    """Move the cell into `layout`, then end its serving process inside a create."""
    with _pages_stay_in_files(root) if layout == "files" else nullcontext():
        step(root, host, f"migrate:{FIRST}", monkeypatch)
    assert mode.store_mode_active(root) is (layout == "store")
    _own_process(monkeypatch)
    child = multiprocessing.get_context("spawn").Process(
        target=_create_and_die, args=(dict(os.environ), str(root), where))
    child.start()
    child.join(300)
    assert child.exitcode == KILLED
    assert authority.PENDING_CREATE in store_meta(root), "the create did not commit, so this proves nothing"


@pytest.mark.parametrize("layout", ["store", "files"])
@pytest.mark.parametrize("where", ["_finish_routine", "_cut_over"])
def test_a_start_finishes_the_create_that_an_ended_process_left(cell, monkeypatch, layout, where):
    """Defect: the cell never starts again, or loses its Records for good, after a restart inside a create."""
    root, host = cell
    before = served(root, monkeypatch)
    _leave_a_create(root, host, monkeypatch, layout, where)

    assert step(root, host, None, monkeypatch)["mode"] == (mode.STORE_MODE if layout == "store" else mode.FILE_MODE)

    assert authority.PENDING_CREATE not in store_meta(root)
    assert DAILY in {entry["collection_id"] for entry in authority.parse_marker(
        root, authority.read_marker(root))["collections"]}
    assert served(root, monkeypatch, save="after-the-create") == before | {"after-the-create"}


def test_a_rollback_key_acts_on_a_cell_with_an_unfinished_create(cell, monkeypatch):
    """Defect: the operator's way back uses up its key on a refusal that the start itself can repair."""
    root, host = cell
    before = served(root, monkeypatch)
    _leave_a_create(root, host, monkeypatch, "store")

    assert step(root, host, f"rollback:{SECOND}", monkeypatch) == {
        "mode": mode.FILE_MODE, "last_outcome": cell_store.ROLLED_BACK}

    assert served(root, monkeypatch) == before


def test_a_move_key_acts_on_a_cell_with_an_unfinished_create(cell, monkeypatch):
    """Defect: the start finished the create, whose page the word index had not seen, and so refused its own move."""
    root, host = cell
    before = served(root, monkeypatch)
    _leave_a_create(root, host, monkeypatch, "files", "_cut_over")
    reference = cell_store.readiness_block(root)["retry_after"]

    moved = step(root, host, f"migrate:{reference}:{SECOND}", monkeypatch)

    assert (moved["mode"], moved["last_outcome"]) == (mode.STORE_MODE, cell_store.MIGRATED)

    assert authority.PENDING_CREATE not in store_meta(root)
    assert served(root, monkeypatch) == before


def test_a_restore_with_an_unfinished_create_starts_on_a_fresh_lease_database(cell, monkeypatch):
    """Defect: a backup taken inside a create cannot be served, because nothing cuts the fence for it."""
    root, host = cell
    before = served(root, monkeypatch)
    _leave_a_create(root, host, monkeypatch, "store")
    for suffix in ("", "-wal", "-shm"):
        Path(f"{embedded_lease.database_path(root)}{suffix}").unlink(missing_ok=True)

    assert step(root, host, None, monkeypatch)["mode"] == mode.STORE_MODE

    assert authority.PENDING_CREATE not in store_meta(root)
    assert served(root, monkeypatch) == before


@pytest.mark.parametrize("layout", ["store", "files"])
def test_a_create_that_kept_copies_hold_waits_and_the_cell_serves(cell, monkeypatch, layout):
    """Defect: leftover copies that only their owner may delete keep the cell down."""
    root, host = cell
    before = served(root, monkeypatch)
    _leave_a_create(root, host, monkeypatch, layout)
    for letter in "ab":
        workspace = replica.replica_path(root).parent / f"{replica.WORKSPACE_PREFIX}{letter * 32}"
        workspace.mkdir()
        (workspace / "stage.sqlite").write_bytes(b"an unproved copy")

    step(root, host, None, monkeypatch)

    assert authority.PENDING_CREATE in store_meta(root)
    assert served(root, monkeypatch, held=True) == before


def test_a_file_mode_cell_logs_why_its_collection_store_did_not_open(cell, monkeypatch, caplog):
    """Defect: a Cloud log drops a plain message, so nobody learns why the records are refused."""
    root, host = cell
    with _pages_stay_in_files(root):
        step(root, host, f"migrate:{FIRST}", monkeypatch)
    _damage(root, "the store is no database")

    step(root, host, None, monkeypatch)

    logged = [record for record in caplog.records if getattr(record, "event", None) == "cell_store_not_opened"]
    assert logged and logged[-1].fields["code"]


@pytest.mark.parametrize("event", ["cell_store_step_failed", "cell_store_interrupted_change_kept"])
def test_a_cell_logs_why_its_store_step_stopped(cell, monkeypatch, caplog, event):
    """Defect: a Cloud log dropped the cause of a move, or of a clean-up, that ended in an unexpected error."""
    root, host = cell

    def fail(*_args, **_kwargs):
        raise OSError("a private path")

    if event == "cell_store_step_failed":
        monkeypatch.setattr(cell_store, "_migrate", fail)
    else:
        monkeypatch.setattr(marker, "rollback_owes", lambda _root: marker.HAND_BACK_OWED)
        monkeypatch.setattr(rollback, "apply_route", fail)

    step(root, host, f"migrate:{FIRST}" if event == "cell_store_step_failed" else None, monkeypatch)

    logged = [record for record in caplog.records if getattr(record, "event", None) == event]
    assert [record.fields for record in logged] == [{"code": "OSError"}]
    assert "private" not in caplog.text
    assert not mode.store_mode_active(root)


def test_the_cells_start_prints_the_code_of_a_store_event():
    """Defect: the start's own output named the event and not its cause."""
    run = subprocess.run([sys.executable, "-c", (
        "import logging, sys\n"
        "from evermatter import __main__ as cli, cell_init, cell_store\n"
        "def fail(*_args, **_kwargs):\n"
        "    cell_store._log_store_event(logging.ERROR, 'cell_store_not_opened', OSError('a private path'))\n"
        "    raise cell_init.CellInitError('INVENTED', 'invented', 'invented')\n"
        "cell_init.run_cell_init = fail\n"
        "sys.exit(cli._cell_init_main(['--vault', '/an-invented-vault']))\n")], capture_output=True, text=True, timeout=120)
    assert run.returncode == 1
    assert "event=cell_store_not_opened code=OSError" in run.stderr and "private" not in run.stderr


def test_a_cell_that_moves_inside_an_update_brings_the_indexes_of_the_last_image(cell, monkeypatch):
    """Defect: the graph index of the last image refused the move, and so did a page that the word index had missed."""
    root, host = cell
    build_indexes(root)
    with closing(sqlite3.connect(epistemic_graph.sidecar_path(root))) as graph, graph:
        graph.execute(
            "UPDATE graph_meta SET value = ? WHERE key = 'schema_version'", (str(epistemic_graph.SCHEMA_VERSION - 1),))
    (root / "Knowledge Base/Notes").mkdir(parents=True, exist_ok=True)
    (root / "Knowledge Base/Notes/Late.md").write_text("---\ntitle: Late\ntype: note\n---\n# Late\n\nA wombat.\n")

    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["mode"] == mode.STORE_MODE
    assert served(root, monkeypatch, save="after") >= {"after"}

    _own_process(monkeypatch)
    assert step(root, host, f"rollback:{SECOND}", monkeypatch)["mode"] == mode.FILE_MODE
    build_indexes(root)  # as the start of the service does for any graph index of an earlier image
    with closing(sqlite3.connect(epistemic_graph.sidecar_path(root))) as graph:
        assert graph.execute("SELECT value FROM graph_meta WHERE key = 'schema_version'").fetchone() == (
            str(epistemic_graph.SCHEMA_VERSION),)


BROKEN_FRONT = b"---\ntitle: Broken\ntype: note\nsource:\n    label: some text readytags: [a, b]\n  other: x: y\n---\n# Broken\n"
NOT_UTF_8 = b"---\ntitle: Broken\ntype: note\n---\n# Broken\n\nT\xf5de.\n"


@pytest.mark.parametrize(("folder", "body"), [
    ("_trash/2026-01-02", BROKEN_FRONT), ("Notes", BROKEN_FRONT), ("Notes", NOT_UTF_8),
], ids=["trash", "front-matter", "not-utf-8"])
def test_a_page_that_cannot_be_read_moves_and_comes_back_byte_for_byte(cell, monkeypatch, folder, body):
    """A lost line break ran a nested value into the next key, or another encoding wrote the page: the move keeps it."""
    root, host = cell
    broken = f"Knowledge Base/{folder}/Broken.md"
    with pytest.raises((vault.FrontmatterError, UnicodeDecodeError)):
        vault.parse_frontmatter(body.decode(), custody=True)
    (root / broken).parent.mkdir(parents=True, exist_ok=True)
    (root / broken).write_bytes(body)

    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["mode"] == mode.STORE_MODE
    with closing(sqlite3.connect(connection.store_path(root))) as db:
        assert db.execute("SELECT body, frontmatter_json FROM store_pages WHERE path = ?", (broken,)).fetchone() == (body, None)
    assert served(root, monkeypatch, save="after") >= {"after"}

    _own_process(monkeypatch)
    assert step(root, host, f"rollback:{SECOND}", monkeypatch)["mode"] == mode.FILE_MODE
    assert (root / broken).read_bytes() == body
