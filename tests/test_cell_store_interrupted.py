"""A cell-init killed before the store commit leaves a file-mode cell that still backs up and can retry."""

from __future__ import annotations

import importlib
import multiprocessing
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from hard_kill import KILLED, kill_self
from test_cell_store import CELL_RELEASED, FIRST, SECOND, cell, step  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import BETA, vault  # noqa: F401
from test_vault_store_rollback_stops import (
    SENTENCE,
    a_full_disk,
    compactions,
    in_the_store_files,
    later_writes,
    owes_a_clean_up,
    without_overwriting,
)

from evermatter import cell_backup_store, cell_store, embedded_lease, state_migration
from evermatter.collection_store import authority, capability, connection, replica
from evermatter.vault_store import availability, marker, migrate, mode, rollback

pytestmark = pytest.mark.timeout(110)
#: The last step that finished before the kill, in the order in which an install takes them.
POINTS = {
    "store id": (state_migration, "record_vault_store_compatibility"),
    "claim": (migrate, "_record_claim"),
    "publication": (migrate, "_require_published"),
    "rows": (migrate, "_recheck_files"),
}


@pytest.fixture
def placed(cell, tmp_path, monkeypatch):  # noqa: F811
    """The cell with its state under the host root, where the backup Job reads it."""
    root, host = cell
    state = host / ".local/state/evermatter/state"
    state.parent.mkdir(parents=True)
    Path(os.environ["EVERMATTER_STATE_ROOT"]).rename(state)
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state))
    monkeypatch.setenv("EVERMATTER_CLOUD_STORE_BACKUP_CHECKS", "1")
    return root, host


def _as_cell_init(environment):
    os.environ.clear()
    os.environ.update(environment)
    from evermatter import records

    capability.RELEASED = CELL_RELEASED
    records._capture_sweep_carrier = records._due_state_carrier = lambda *a, **kw: None


def _die_in(environment, point, root, host, key):
    """A cell-init process that the system kills right after ``point`` returns."""
    _as_cell_init(environment)
    module, name = point
    owner = importlib.import_module(module)
    whole = getattr(owner, name)

    def then_die(*arguments, **options):
        whole(*arguments, **options)
        kill_self()

    setattr(owner, name, then_die)
    cell_store.run_in_cell(Path(root), host_root=Path(host), key=key)


def _killed(point, root, host, key):
    owner, name = point
    child = multiprocessing.get_context("spawn").Process(
        target=_die_in, args=(dict(os.environ), (owner.__name__, name), str(root), str(host), key))
    child.start()
    child.join(90)
    assert child.exitcode == KILLED


def _backs_up_and_retries(root, host, report, monkeypatch):
    assert report["mode"] == mode.FILE_MODE and report["last_outcome"] == cell_store.INTERRUPTED
    assert mode.state(root) == mode.FILE_MODE
    assert marker.read_replica(root).state != marker.STORE
    availability.require_servable(root)
    _keeps_collections(root)
    retried = step(root, host, f"migrate:{report['retry_after']}:{SECOND}", monkeypatch)
    assert retried == {"mode": mode.STORE_MODE, "last_outcome": cell_store.MIGRATED}
    assert cell_backup_store.members(root.parent, root)


def _store(root):
    return connection.store_path(root)


def _rows(root):
    """Every row of the collections in the store, and the marker that routes them there."""
    with closing(sqlite3.connect(f"{_store(root).as_uri()}?mode=ro", uri=True)) as reader:
        tables = ("items", "item_versions", "collections", "txns")
        found = {name: reader.execute(f"SELECT * FROM {name} ORDER BY 1, 2").fetchall() for name in tables}  # noqa: S608
    assert found["item_versions"]
    return found, authority.read_marker(root)


def _keeps_collections(root):
    """A cell on files backs up the store that holds its collections."""
    required = cell_backup_store.members(root.parent, root)
    assert {str(_store(root)), str(_store(root).parent / embedded_lease.DATABASE_NAME)} <= required.keys()


def _die_in_the_swap(environment, root, host, key):
    """A cell-init whose rollback the system kills between the two renames that replace the vault's replica."""
    _as_cell_init(environment)
    drop, give_up = rollback._drop_id, replica._Publisher.rename

    def unnamed(self, *arguments, **options):
        give_up(self, *arguments, **options)
        kill_self()

    def dropped(*arguments, **options):
        drop(*arguments, **options)
        replica._Publisher.rename = unnamed

    rollback._drop_id = dropped
    cell_store.run_in_cell(Path(root), host_root=Path(host), key=key)


def _checks_as_files(root):
    """A clone of the killed cell restores, and its snapshot must still hold the store and its log."""
    required = cell_backup_store.members(root.parent, root)
    assert str(_store(root)) in required
    cell_backup_store.check_restore(root.parent, root)
    away = _store(root).with_name("away")
    _store(root).rename(away)
    with pytest.raises(cell_backup_store.IncompleteStore):
        cell_backup_store.check_restore(root.parent, root)
    away.rename(_store(root))


@pytest.mark.parametrize("point", POINTS)
def test_a_conversion_killed_before_its_commit_still_backs_up_and_retries(placed, monkeypatch, point):
    """Defect: the killed attempt's store id refuses every backup, so no restore point can admit the retry."""
    root, host = placed
    before = _rows(root)
    _killed(POINTS[point], root, host, f"migrate:{FIRST}")
    assert mode.state(root) == mode.INTERRUPTED_ACTIVATION
    _checks_as_files(root)
    # The Secret keeps the consumed key when the container restarts in the same pod.
    report = step(root, host, f"migrate:{FIRST}", monkeypatch)
    assert _rows(root) == before, "the clean-up took rows that only the store holds"
    _backs_up_and_retries(root, host, report, monkeypatch)


def test_a_killed_conversion_leaves_no_copy_of_the_notes(placed, monkeypatch):
    """Defect: the copy stays until a retry runs, takes the room that the retry needs, and goes into each backup."""
    root, host = placed
    _killed((migrate, "verify_staged"), root, host, f"migrate:{FIRST}")
    state = _store(root).parent
    assert list(state.glob(f"{migrate.STAGING_PREFIX}*"))
    report = step(root, host, f"migrate:{FIRST}", monkeypatch)
    assert report["last_outcome"] == cell_store.INTERRUPTED
    assert not list(state.glob(f"{migrate.STAGING_PREFIX}*"))


@pytest.mark.parametrize("last", [(marker, "clear"), (rollback, "_drop_id")], ids=["before", "after"])
def test_a_killed_clean_up_finishes_at_the_next_start(placed, monkeypatch, last):
    """Defect: a clean-up that dies too leaves the cell without a backup for good."""
    root, host = placed
    _killed(POINTS["publication"], root, host, f"migrate:{FIRST}")
    _killed(last, root, host, None)
    _backs_up_and_retries(root, host, step(root, host, None, monkeypatch), monkeypatch)


def test_a_store_that_lost_its_log_is_not_an_interrupted_conversion(placed):
    """Defect: a restore without the write-ahead log passes as file mode and the committed pages are gone."""
    root, host = placed
    _killed((migrate, "_install"), root, host, f"migrate:{FIRST}")
    log = _store(root).with_name(_store(root).name + "-wal")
    assert log.stat().st_size
    assert str(log) in cell_backup_store.members(root.parent, root)
    for leftover in (log, log.with_name(log.name.replace("-wal", "-shm"))):
        leftover.unlink(missing_ok=True)
    with pytest.raises(cell_backup_store.IncompleteStore):
        cell_backup_store.check_restore(root.parent, root)


def test_the_replica_convicts_a_moved_vault_that_lost_its_store_and_manifest(placed, monkeypatch):
    """Defect: a volume that lost its whole state passes as a vault that never moved."""
    root, host = placed
    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["mode"] == mode.STORE_MODE
    assert cell_backup_store.members(root.parent, root)
    for path in _store(root).parent.glob(_store(root).name + "*"):
        path.unlink()
    (_store(root).parent / state_migration.MANIFEST_NAME).unlink()
    with pytest.raises(cell_backup_store.IncompleteStore):
        cell_backup_store.members(root.parent, root)


def test_a_cell_whose_rollback_died_inside_the_replica_swap_finishes_at_its_next_start(placed, monkeypatch):
    """A cell on files whose vault keeps no replica, and which then cannot move again."""
    root, host = placed
    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["mode"] == mode.STORE_MODE
    child = multiprocessing.get_context("spawn").Process(
        target=_die_in_the_swap, args=(dict(os.environ), str(root), str(host), f"rollback:{SECOND}"))
    child.start()
    child.join(90)
    assert child.exitcode == KILLED
    assert (mode.state(root), marker.read_replica(root).state) == (mode.FILE_MODE, marker.ABSENT)
    availability.require_servable(root)
    # The container restarts in the same pod, so the Secret still names the consumed key.
    report = step(root, host, f"rollback:{SECOND}", monkeypatch)
    assert (report["mode"], marker.read_replica(root).state) == (mode.FILE_MODE, marker.CLEAR)
    _keeps_collections(root)
    retried = step(root, host, f"migrate:{report['retry_after']}:89ab2345", monkeypatch)
    assert retried["mode"] == mode.STORE_MODE


def _is_clean(root):
    """The dropped pages' text and room are out of the store file and out of its log."""
    assert not in_the_store_files(root), "the text of a dropped page is still in the store's files"
    with closing(sqlite3.connect(f"{_store(root).as_uri()}?mode=ro", uri=True)) as reader:
        return reader.execute("PRAGMA freelist_count").fetchone() == (0,)


def _moved(root, host, monkeypatch):
    monkeypatch.setattr(connection, "_apply_writer_pragmas", without_overwriting())
    assert step(root, host, f"migrate:{FIRST}", monkeypatch)["mode"] == mode.STORE_MODE
    assert in_the_store_files(root)


def _serves_its_files(root):
    assert mode.state(root) in (mode.FILE_MODE, mode.INTERRUPTED_ROLLBACK)
    availability.require_servable(root)
    assert SENTENCE in (root / BETA).read_bytes()
    _keeps_collections(root)
    cell_backup_store.check_restore(root.parent, root)


def _die_in_the_clean_up(environment, last, root, host, key):
    """A cell-init whose rollback the system kills right after it dropped the id, or while SQLite compacts the store."""
    _as_cell_init(environment)
    connection._apply_writer_pragmas = without_overwriting()
    if last == "dropped the id":
        return _die_in(environment, (rollback.__name__, "_drop_id"), root, host, key)

    class Dying(connection._CONNECTION_FACTORY):
        def execute(self, statement, *arguments):
            if statement == "VACUUM":
                self.set_progress_handler(kill_self, 1000)
            return super().execute(statement, *arguments)

    connection._CONNECTION_FACTORY = Dying
    cell_store.run_in_cell(Path(root), host_root=Path(host), key=key)


#: The last thing that the killed rollback did, and the mode that the next start then finds.
CLEAN_UP = {"began to compact the store": mode.INTERRUPTED_ROLLBACK, "dropped the id": mode.FILE_MODE}


@pytest.mark.parametrize("last", CLEAN_UP)
def test_a_cell_whose_rollback_died_in_its_clean_up_finishes_it_at_its_next_start(placed, monkeypatch, last):
    """A clean-up that no later start of the cell finishes, so the store file keeps the pages that it dropped."""
    root, host = placed
    _moved(root, host, monkeypatch)
    child = multiprocessing.get_context("spawn").Process(
        target=_die_in_the_clean_up, args=(dict(os.environ), last, str(root), str(host), f"rollback:{SECOND}"))
    child.start()
    child.join(90)
    assert child.exitcode == KILLED
    found = mode.state(root)
    _serves_its_files(root)  # between the kill and the next start, the cell backs up and a clone of it restores

    report = step(root, host, f"rollback:{SECOND}", monkeypatch)

    assert (report["mode"], mode.state(root)) == (mode.FILE_MODE, mode.FILE_MODE)
    assert marker.read_replica(root).state == marker.CLEAR
    assert _is_clean(root)
    _serves_its_files(root)
    assert found == CLEAN_UP[last]


def test_a_cell_whose_store_cannot_be_compacted_serves_and_compacts_it_at_a_later_start(placed, monkeypatch, caplog):
    """A full disk that keeps a cell from its files, or a clean-up that nothing remembers once there is room."""
    root, host = placed
    _moved(root, host, monkeypatch)
    with a_full_disk(monkeypatch):
        for key in (f"rollback:{SECOND}", None):  # the rollback itself, and a later start while the disk is still full
            assert step(root, host, key, monkeypatch) == {
                "mode": mode.FILE_MODE, "last_outcome": cell_store.ROLLED_BACK}
            assert mode.state(root) == mode.FILE_MODE, "an earlier release refuses the vault"
            assert marker.read_replica(root).state == marker.CLEAR
            _serves_its_files(root)
            assert in_the_store_files(root)

    assert step(root, host, None, monkeypatch)["mode"] == mode.FILE_MODE
    assert _is_clean(root)
    _serves_its_files(root)
    assert _unfinished_clean_ups(caplog) == ["SQLITE_FULL"] * 2


def _unfinished_clean_ups(caplog):
    return [record.fields["code"] for record in caplog.records
            if getattr(record, "event", None) == "vault_store_compaction_failed"]


def test_a_cell_finishes_a_clean_up_after_later_saves_took_the_free_pages(placed, monkeypatch):
    """A clean-up that nothing remembers once the store file has no free page, while the dropped text can remain."""
    root, host = placed
    _moved(root, host, monkeypatch)
    with a_full_disk(monkeypatch):
        step(root, host, f"rollback:{SECOND}", monkeypatch)
    later_writes(root, take=True)

    ran = compactions(monkeypatch)
    assert step(root, host, None, monkeypatch)["mode"] == mode.FILE_MODE
    assert len(ran) == 1
    assert _is_clean(root) and not owes_a_clean_up(root)
    step(root, host, None, monkeypatch)
    assert len(ran) == 1


def test_a_cell_whose_store_is_read_during_its_rollback_says_so_and_cleans_up_at_its_next_start(
    placed, monkeypatch, caplog,
):
    """A clean-up that a reader held back, of which the cell says nothing and which no later start finishes."""
    root, host = placed
    _moved(root, host, monkeypatch)
    with closing(sqlite3.connect(f"{_store(root).as_uri()}?mode=ro", uri=True, isolation_level=None)) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT count(*) FROM store_pages").fetchone()[0]
        assert step(root, host, f"rollback:{SECOND}", monkeypatch) == {
            "mode": mode.FILE_MODE, "last_outcome": cell_store.ROLLED_BACK}
        assert in_the_store_files(root)
    assert _unfinished_clean_ups(caplog) == ["LOG_IN_USE"]

    ran = compactions(monkeypatch)
    assert step(root, host, None, monkeypatch)["mode"] == mode.FILE_MODE
    assert len(ran) == 1
    assert _is_clean(root) and not owes_a_clean_up(root)
    assert _unfinished_clean_ups(caplog) == ["LOG_IN_USE"]


def test_a_rolled_back_cell_still_backs_up(placed, monkeypatch):
    root, host = placed
    step(root, host, f"migrate:{FIRST}", monkeypatch)
    assert step(root, host, f"rollback:{SECOND}", monkeypatch)["mode"] == mode.FILE_MODE
    _keeps_collections(root)


@pytest.mark.parametrize("damage", ["missing", "unreadable"])
def test_a_cell_on_files_needs_its_collection_store(placed, damage):
    """Defect: a snapshot without the only current rows passes, because the pages are still files."""
    root, _host = placed
    assert mode.state(root) == mode.FILE_MODE
    assert str(_store(root)) in cell_backup_store.members(root.parent, root)
    for path in _store(root).parent.glob(_store(root).name + "*"):
        path.unlink()
    if damage == "unreadable":
        _store(root).write_bytes(b"not a database" * 512)
    with pytest.raises(cell_backup_store.IncompleteStore):
        cell_backup_store.check_restore(root.parent, root)
