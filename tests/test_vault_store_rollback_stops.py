"""A store-mode rollback that stops at any point has a way on, and its own command or its own text leads there.

OpenSpec make-vault-store-canonical, "A migration moves a vault into the store and rolls back". The stops are real:
the operating system kills the process that rolls back. The sweep kills it before each durable step of the rollback.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from hard_kill import KILLED, kill_self
from test_collection_store_migration import OPERATOR, printed, start_service
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import OPERATOR_SECRET, coordinator_url  # noqa: F401
from test_vault_store_marker import admit_once, as_root
from test_vault_store_migration import (
    ALPHA,
    BETA,
    GAMMA,
    RELEASED,
    SHORT_LEASE_TTL,
    migrate_apply,
    queue_change,
    rollback_apply,
    store_mode,
    vault,  # noqa: F401
)

from evermatter import __main__ as cli
from evermatter import records, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store import capability, connection, replica, schema
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope
from evermatter.held_fs import HeldFsError, is_probe_entry
from evermatter.vault_store import availability, importer, marker, mode, rollback, write

PERSON = b"# Alpha\n\nThe person's own words.\n"
VACATED = b"# Beta\n\nThe person's last words on a page that the store then removed.\n"
QUEUED = b"# Gamma\n\nA page that waited for its file.\n"

#: An invented sentence of one page of the test vault.
SENTENCE = b"The tide table that the lighthouse keeper reads."


def without_overwriting(pragmas=connection._apply_writer_pragmas):
    """The writer's pragmas for a SQLite build that leaves freed pages as they are. Some builds overwrite them,
    and a test on such a build would pass whether or not the store is compacted."""
    def apply(conn):
        pragmas(conn)
        conn.execute("PRAGMA secure_delete=OFF")

    return apply


def in_the_store_files(root):
    """Whether the store file or its write-ahead log still has the sentence of a page."""
    store = connection.store_path(root)
    return any(SENTENCE in path.read_bytes() for path in (store, store.with_name(f"{store.name}-wal")) if path.exists())


def _sqlite_says(error, name):
    error.sqlite_errorcode, error.sqlite_errorname = getattr(sqlite3, name), name
    return error


@contextmanager
def no_compaction(monkeypatch, error):
    """Within this block SQLite answers a compaction with ``error``."""
    class Refuses(connection._CONNECTION_FACTORY):
        def execute(self, statement, *arguments):
            if statement == "VACUUM":
                raise error
            return super().execute(statement, *arguments)

    with monkeypatch.context() as refusing:
        refusing.setattr(connection, "_CONNECTION_FACTORY", Refuses)
        yield


def a_full_disk(monkeypatch):
    """Within this block SQLite has no room to compact a store."""
    return no_compaction(
        monkeypatch, _sqlite_says(sqlite3.OperationalError("database or disk is full"), "SQLITE_FULL"))


def restores_only_a_later_backup(text):
    """Whether a text about a damaged store keeps the pages in their files: an older backup would replace them."""
    return ("keep a copy of the store's files" in text and "need no restore" in text
            and "only from a backup that was made after this vault went back to files" in text)


def compactions(monkeypatch):
    """A list that gets an entry each time this process compacts a store from now on."""
    seen = []

    class Seen(connection._CONNECTION_FACTORY):
        def execute(self, statement, *arguments):
            if statement == "VACUUM":
                seen.append(statement)
            return super().execute(statement, *arguments)

    monkeypatch.setattr(connection, "_CONNECTION_FACTORY", Seen)
    return seen


def owes_a_clean_up(root):
    """Whether the store records that the clean-up of a rollback did not finish."""
    with closing(connection._open_read_only(connection.store_path(root), 5000)[0]) as store:
        return store.execute("SELECT 1 FROM store_meta WHERE key = 'vault_store_clean_up'").fetchone() is not None


def later_writes(root, *, take):
    """What saves do to the room in the store file after a rollback: with ``take`` they use every free page, else
    they drop rows and leave free pages."""
    with closing(sqlite3.connect(connection.store_path(root), isolation_level=None)) as store:
        def free():
            return store.execute("PRAGMA freelist_count").fetchone()[0]

        count = 0
        while free() if take else count < 20:
            store.execute("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)", (f"later_{count}", "x" * 9000))
            count += 1
        if not take:
            store.execute("DELETE FROM store_meta WHERE key LIKE 'later_%'")
        assert count and bool(free()) != take


def _as_the_owners_process(environment, released):
    os.environ.clear()
    os.environ.update(environment)
    records._capture_sweep_carrier = records._due_state_carrier = lambda *a, **kw: None
    capability.RELEASED = released


# --- the hand-back that a committed rollback still owes the vault's replica ----------------------

#: The last step that the killed rollback finished, and what the vault's replica then says.
OWED = {"dropped the id": marker.STORE, "took the former replica's name": marker.ABSENT}


def _roll_back_and_die(environment, released, export, last):
    """`rollback --apply` in a fresh interpreter that the system kills after ``last``, past the store commit."""
    _as_the_owners_process(environment, released)
    drop, give_up = rollback._drop_id, replica._Publisher.rename

    def unnamed(self, *arguments, **options):
        give_up(self, *arguments, **options)
        kill_self()

    def dropped(*arguments):
        drop(*arguments)
        if last == "dropped the id":
            kill_self()
        replica._Publisher.rename = unnamed

    rollback._drop_id = dropped
    with library_scope():
        cli._store_mode_main(["rollback", "--vault", environment["EVERMATTER_VAULT_PATH"], "--apply",
                              "--export-to", export, "--why", "kill"])
    os._exit(0)


def _stopped_in_its_hand_back(root, export, last):
    child = multiprocessing.get_context("spawn").Process(target=_roll_back_and_die, args=(
        {**os.environ, OPERATOR: OPERATOR_SECRET, "EVERMATTER_WRITER_LEASE_TTL": SHORT_LEASE_TTL},
        RELEASED, str(export), last))
    child.start()
    child.join(120)
    assert child.exitcode == KILLED
    client = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env())
    _until(lambda: (client.status().expires_at or 0) < time.time(), seconds=30)
    assert (mode.state(root), marker.read_replica(root).state) == (mode.FILE_MODE, OWED[last])
    availability.require_servable(root)


@pytest.mark.parametrize("last", OWED)
def test_the_same_command_finishes_a_rollback_that_died_in_its_hand_back(vault, capsys, tmp_path, last):  # noqa: F811
    """A command that calls the vault "not in store mode" while its replica still keeps every other state root
    out, or has no name at all, so the owner of the rollback cannot finish it."""
    assert migrate_apply(vault) == 0
    export = tmp_path / "export"
    _stopped_in_its_hand_back(vault, export, last)
    capsys.readouterr()

    assert store_mode(vault, "rollback", "--dry-run", operator=False) == 0, capsys.readouterr().err
    assert printed(capsys)["hand_back_owed"] is True
    assert rollback_apply(vault, export) == 0, capsys.readouterr().err
    finished = printed(capsys)
    assert (finished["status"], finished["vault_marker"]) == ("rolled-back", marker.CLEAR)
    assert (mode.state(vault), marker.read_replica(vault).state) == (mode.FILE_MODE, marker.CLEAR)

    assert rollback_apply(vault, export) == 1
    refusal = capsys.readouterr().err
    assert "VAULT_STORE_NOT_ACTIVE" in refusal and "Start the service" in refusal


def test_a_rollback_that_nothing_stopped_owes_nothing(vault, capsys, tmp_path):  # noqa: F811
    """A result that sends the owner to a clean-up that is done."""
    assert migrate_apply(vault) == 0
    capsys.readouterr()
    assert rollback_apply(vault, tmp_path / "export") == 0, capsys.readouterr().err
    done = printed(capsys)
    assert (done["status"], done["vacuum"]) == ("rolled-back", "done")
    assert "clean_up" not in done
    assert not any(_left_in_the_store(vault))


def test_a_rollback_that_could_not_compact_the_store_says_so_and_finishes_later(vault, capsys, tmp_path, monkeypatch):  # noqa: F811
    """A full disk after which the command says nothing of the clean-up, and no command finishes it."""
    assert migrate_apply(vault) == 0
    export = tmp_path / "export"
    capsys.readouterr()
    with a_full_disk(monkeypatch):
        assert rollback_apply(vault, export) == 0, capsys.readouterr().err
    left = printed(capsys)
    assert (left["status"], left["vacuum"]) == ("rolled-back", "failed: SQLITE_FULL")
    assert "Make room" in left["clean_up"] and "collections export" in left["clean_up"]
    assert (mode.state(vault), marker.read_replica(vault).state) == (mode.FILE_MODE, marker.CLEAR)
    availability.require_servable(vault)
    assert _left_in_the_store(vault)[0]
    later_writes(vault, take=True)

    assert store_mode(vault, "rollback", "--dry-run", operator=False) == 0, capsys.readouterr().err
    assert printed(capsys)["clean_up_owed"] is True
    assert "run this command again" in left["clean_up"]
    assert rollback_apply(vault, export) == 0, capsys.readouterr().err
    assert "clean_up" not in printed(capsys)
    assert not any(_left_in_the_store(vault))
    later_writes(vault, take=False)
    assert rollback_apply(vault, export) == 1
    assert "VAULT_STORE_NOT_ACTIVE" in capsys.readouterr().err


@pytest.mark.parametrize("code", ["SQLITE_CORRUPT", "SQLITE_NOTADB"])
def test_a_compaction_that_finds_the_store_damaged_does_not_ask_for_room(vault, capsys, tmp_path, monkeypatch, code):  # noqa: F811
    """The compaction is often the first step that reads the whole store. Its owner makes room again and again."""
    assert migrate_apply(vault) == 0
    capsys.readouterr()
    with no_compaction(monkeypatch, _sqlite_says(sqlite3.DatabaseError("the store is damaged"), code)):
        assert rollback_apply(vault, tmp_path / "export") == 0, capsys.readouterr().err
    left = printed(capsys)
    assert (left["status"], left["vacuum"]) == ("rolled-back", f"failed: {code}")
    assert "Make room" not in left["clean_up"] and restores_only_a_later_backup(left["clean_up"])
    assert owes_a_clean_up(vault) and mode.state(vault) == mode.FILE_MODE


def _roll_back_on_a_small_disk(root, exports, answer):
    """Roll a vault back in a mount namespace where the disk of its state root has room for a few pages only when
    the compaction starts. The room comes back after the step that drops the id, and the command runs again."""
    records._capture_sweep_carrier = records._due_state_carrier = lambda *a, **kw: None
    capability.RELEASED = RELEASED
    state = Path(os.environ["EVERMATTER_STATE_ROOT"])
    before, ballast = state.with_name("before"), state / "ballast"
    shutil.copytree(state, before, symlinks=True)
    subprocess.run(["mount", "-t", "tmpfs", "-o", "size=64m,mode=700", "tmpfs", str(state)], check=True)
    shutil.copytree(before, state, symlinks=True, dirs_exist_ok=True)
    found, drop = {}, rollback._drop_id

    class Fills(connection._CONNECTION_FACTORY):
        def execute(self, statement, *arguments):
            if statement == "VACUUM" and not found:
                assert super().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
                with ballast.open("wb") as filled:
                    os.posix_fallocate(filled.fileno(), 0, shutil.disk_usage(state).free - 64 * 1024)
                found["free"] = shutil.disk_usage(state).free
            return super().execute(statement, *arguments)

    def dropped(*arguments):
        try:
            drop(*arguments)
        finally:
            ballast.unlink(missing_ok=True)

    connection._CONNECTION_FACTORY, rollback._drop_id = Fills, dropped
    with library_scope():
        done = rollback.apply_route(root, export_to=exports[0], why="small disk", rebuild=False)
        found |= {"vacuum": done["vacuum"], "id": done.get("compatibility_id"), "mode": mode.state(root),
                  "owed": owes_a_clean_up(root)}
        done = rollback.apply_route(root, export_to=exports[1], why="small disk", rebuild=False)
    found["later"] = [done["vacuum"], mode.state(root), owes_a_clean_up(root)]
    answer.write_text(json.dumps(found))


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux gives a test a small disk of its own")
def test_a_compaction_that_fills_the_disk_leaves_room_to_drop_the_id(vault, tmp_path):  # noqa: F811
    """The log of the failed compaction takes the last room, and then the vault state cannot give up the id."""
    if subprocess.run(["unshare", "-rm", "true"], capture_output=True).returncode != 0:
        pytest.skip("the host denies unprivileged user and mount namespaces")
    assert migrate_apply(vault) == 0
    answer = tmp_path / "answer.json"
    work = ("import sys; from pathlib import Path; import test_vault_store_rollback_stops as stops; "
            "root, first, second, answer = map(Path, sys.argv[1:]); "
            "stops._roll_back_on_a_small_disk(root, (first, second), answer)")
    ended = subprocess.run(
        ["unshare", "-rm", sys.executable, "-c", work, str(vault), str(tmp_path / "first"), str(tmp_path / "second"),
         str(answer)],
        env={**os.environ, OPERATOR: OPERATOR_SECRET, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))},
        capture_output=True, text=True, timeout=150,
    )
    assert ended.returncode == 0, ended.stderr[-4000:]
    assert json.loads(answer.read_text()) == {
        "free": 64 * 1024, "vacuum": "failed: SQLITE_FULL", "id": None, "mode": mode.FILE_MODE, "owed": True,
        "later": ["done", mode.FILE_MODE, False],
    }


def test_a_reader_that_holds_the_log_back_is_named_and_the_same_command_empties_it(vault, capsys, tmp_path, monkeypatch):  # noqa: F811
    """A rollback that calls its clean-up done before the store file has the compacted pages."""
    monkeypatch.setattr(connection, "_apply_writer_pragmas", without_overwriting())
    assert migrate_apply(vault) == 0
    export = tmp_path / "export"
    capsys.readouterr()
    store = f"{connection.store_path(vault).as_uri()}?mode=ro"
    with closing(sqlite3.connect(store, uri=True, isolation_level=None)) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT count(*) FROM store_pages").fetchone()[0]
        assert rollback_apply(vault, export) == 0, capsys.readouterr().err
        assert "Stop every program that reads the store, then run this command again" in printed(capsys)["clean_up"]
        assert mode.state(vault) == mode.FILE_MODE and in_the_store_files(vault)
    assert rollback_apply(vault, export) == 0, capsys.readouterr().err
    assert "clean_up" not in printed(capsys)
    assert not in_the_store_files(vault) and not owes_a_clean_up(vault)


@contextmanager
def after_the_compaction(monkeypatch, step):
    """Within this block ``step()`` runs once, between the compaction of a store and what follows it."""
    left = [step]

    class Compacts(connection._CONNECTION_FACTORY):
        def execute(self, statement, *arguments):
            done = super().execute(statement, *arguments)
            if statement == "VACUUM" and left:
                left.pop()()
            return done

    with monkeypatch.context() as stopped:
        stopped.setattr(connection, "_CONNECTION_FACTORY", Compacts)
        yield
    assert not left


@pytest.mark.parametrize("code", ["WRITER_FENCED", "COLLECTION_STORE_LEASE_REQUIRED"])
def test_a_rollback_that_loses_its_lease_after_the_compaction_says_what_is_owed(vault, capsys, tmp_path, monkeypatch, code):  # noqa: F811
    """A committed rollback whose owner reads a bare code. With the first code the coordinator gave the lease up,
    so nothing after it may write; with the second one only the check before the checkpoint failed."""
    assert migrate_apply(vault) == 0
    export, gone = tmp_path / "export", code == "WRITER_FENCED"
    require = connection._require_lease

    def refuse_once(check):
        monkeypatch.setattr(connection, "_require_lease", require)
        require(lambda: False)

    def lose():
        if gone:
            manager, token = writer_lease._ACTIVE_WRITE_FENCE.get()
            manager.client.release(token)
        else:
            monkeypatch.setattr(connection, "_require_lease", refuse_once)

    capsys.readouterr()
    with after_the_compaction(monkeypatch, lose):
        assert rollback_apply(vault, export) == 0, capsys.readouterr().err
    left = printed(capsys)
    assert (left["status"], left["vacuum"]) == ("rolled-back", "done")
    assert "lost its right to write" in left["clean_up"] and "run this command again" in left["clean_up"]
    assert owes_a_clean_up(vault)
    assert left.get("compatibility_id") == ("retained: WRITER_FENCED" if gone else None)
    assert mode.state(vault) == (mode.INTERRUPTED_ROLLBACK if gone else mode.FILE_MODE)
    availability.require_servable(vault)
    assert (vault / ALPHA).is_file()

    assert store_mode(vault, "rollback", "--dry-run", operator=False) == 0, capsys.readouterr().err
    assert printed(capsys)["interrupted_rollback" if gone else "clean_up_owed"] is True
    assert rollback_apply(vault, export) == 0, capsys.readouterr().err
    done = printed(capsys)
    assert (done["vacuum"], done["vault_marker"]) == ("done", marker.CLEAR) and "clean_up" not in done
    assert mode.state(vault) == mode.FILE_MODE and not owes_a_clean_up(vault)


def test_a_rollback_that_lost_its_lease_does_not_compact_the_store(vault, capsys, tmp_path, monkeypatch):  # noqa: F811
    """A command that rewrites the whole store file after another owner could have taken the store."""
    assert migrate_apply(vault) == 0
    export, compact = tmp_path / "export", rollback._compact

    def without_a_lease(writer):
        manager, token = writer_lease._ACTIVE_WRITE_FENCE.get()
        manager.client.release(token)
        return compact(writer)

    ran = compactions(monkeypatch)
    capsys.readouterr()
    with monkeypatch.context() as fenced:
        fenced.setattr(rollback, "_compact", without_a_lease)
        assert rollback_apply(vault, export) == 0, capsys.readouterr().err
    left = printed(capsys)
    assert ran == []
    assert left["vacuum"] == "failed: WRITER_FENCED" and "lost its right to write" in left["clean_up"]
    assert owes_a_clean_up(vault)
    availability.require_servable(vault)
    assert rollback_apply(vault, export) == 0, capsys.readouterr().err
    assert len(ran) == 1 and mode.state(vault) == mode.FILE_MODE and not owes_a_clean_up(vault)


def test_a_service_start_finishes_the_hand_back_too(vault, tmp_path):  # noqa: F811
    """An owner who starts the service after the kill, and whose vault then keeps no replica."""
    assert migrate_apply(vault) == 0
    _stopped_in_its_hand_back(vault, tmp_path / "export", "took the former replica's name")
    service = start_service(vault)
    try:
        assert marker.read_replica(vault).state == marker.CLEAR
    finally:
        service.stop()


def _refusals(root, capsys, export):
    """What the dry run and the apply step print when both refuse."""
    capsys.readouterr()
    for command in (lambda: store_mode(root, "rollback", "--dry-run", operator=False),
                    lambda: rollback_apply(root, export)):
        assert command() == 1
        yield capsys.readouterr().err


def test_a_state_root_that_never_held_the_store_points_to_the_one_that_does(vault, capsys, tmp_path, monkeypatch):  # noqa: F811
    """A person whose shell names the wrong state root, and who reads that the vault's files are its pages."""
    assert migrate_apply(vault) == 0
    as_root(monkeypatch, tmp_path, "other", state="other-state")
    for refusal in _refusals(vault, capsys, tmp_path / "export"):
        assert refusal.startswith("VAULT_STORE_NOT_ACTIVE")
        assert "Start the service on the state root that holds the store" in refusal
        assert "nothing to roll back" not in refusal


def test_a_store_that_cannot_be_read_is_not_called_finished(vault, capsys, tmp_path):  # noqa: F811
    """A replica that still says store beside a store that no command can read: "nothing to roll back" is a guess."""
    assert migrate_apply(vault) == 0
    copy, store = replica.replica_path(vault), connection.store_path(vault)
    published = copy.read_bytes()
    assert rollback_apply(vault, tmp_path / "export") == 0
    copy.write_bytes(published)
    for path in store.parent.glob(f"{store.name}*"):
        path.unlink()
    store.write_bytes(b"no database " * 1000)
    for refusal in _refusals(vault, capsys, tmp_path / "again"):
        assert "the store of this state root cannot be read (DatabaseError, SQLITE_NOTADB)" in refusal
        assert restores_only_a_later_backup(refusal)
        assert "nothing to roll back" not in refusal


def test_a_clean_up_that_waits_for_the_replica_is_not_called_finished(vault, capsys, tmp_path, monkeypatch):  # noqa: F811
    """A vault without its replica, whose store records an owed clean-up: "nothing to roll back" ends the work."""
    assert migrate_apply(vault) == 0
    with a_full_disk(monkeypatch):
        assert rollback_apply(vault, tmp_path / "export") == 0
    copy = replica.replica_path(vault)
    published = copy.read_bytes()
    copy.unlink()
    assert marker.read_replica(vault).state == marker.ABSENT
    for refusal in _refusals(vault, capsys, tmp_path / "again"):
        assert refusal.startswith("VAULT_STORE_NOT_ACTIVE")
        assert "still owes its clean-up" in refusal and "nothing to roll back" not in refusal
    copy.write_bytes(published)  # as the sync brings it back
    assert rollback_apply(vault, tmp_path / "again") == 0, capsys.readouterr().err
    assert not owes_a_clean_up(vault)


@pytest.mark.parametrize("cause, named, damaged", [
    (lambda path: PermissionError(13, "Permission denied", path), "PermissionError", False),
    (lambda path: _sqlite_says(sqlite3.OperationalError(f"unable to open {path}"), "SQLITE_CANTOPEN"),
     "OperationalError, SQLITE_CANTOPEN", False),
    (lambda path: _sqlite_says(sqlite3.OperationalError("disk I/O error"), "SQLITE_IOERR_READ"),
     "OperationalError, SQLITE_IOERR_READ", False),
    (lambda path: _sqlite_says(sqlite3.DatabaseError("malformed"), "SQLITE_CORRUPT_INDEX"),
     "DatabaseError, SQLITE_CORRUPT_INDEX", True),
], ids=["the system refuses", "cannot open", "disk error", "damaged"])
def test_only_a_damaged_store_is_to_be_restored(vault, capsys, tmp_path, monkeypatch, cause, named, damaged):  # noqa: F811
    """An owner whose account cannot open a sound store, who restores a backup over it and loses every Record and
    plan since. Or an owner of a damaged one, who restores a backup from the time in store mode, whose next
    rollback puts its old pages over the files. The refusal also prints no path of a private folder, because it
    goes into a report."""
    def refused(root):
        raise cause(str(connection.store_path(root)))

    monkeypatch.setattr(marker, "hand_back_owed", refused)
    for refusal in _refusals(vault, capsys, tmp_path / "export"):
        assert f"the store of this state root cannot be read ({named})" in refusal
        assert ("restore" in refusal) is damaged and restores_only_a_later_backup(refusal) is damaged
        assert ("as the account that runs the service" in refusal and "do not replace it" in refusal) is not damaged
        assert str(tmp_path) not in refusal


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="this account can write every folder")
def test_a_sound_store_in_a_folder_that_this_account_cannot_write_is_kept(vault, capsys, tmp_path):  # noqa: F811
    """SQLite does not open a store that no program uses when it cannot make its helper files beside it."""
    assert migrate_apply(vault) == 0
    assert rollback_apply(vault, tmp_path / "export") == 0
    store = connection.store_path(vault)
    with closing(sqlite3.connect(store)) as last:
        last.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    copy = store.with_name("copy")  # a new file, so that no connection of this process still has its helper files
    shutil.copy2(store, copy)
    copy.replace(store)
    for helper in ("-wal", "-shm"):
        store.with_name(store.name + helper).unlink(missing_ok=True)
    before, allowed = store.read_bytes(), store.parent.stat().st_mode
    capsys.readouterr()
    store.parent.chmod(0o500)
    try:
        assert store_mode(vault, "rollback", "--dry-run", operator=False) == 1
    finally:
        store.parent.chmod(allowed)
    refusal = capsys.readouterr().err
    assert "the store of this state root cannot be read (OperationalError, SQLITE_" in refusal
    assert "as the account that runs the service" in refusal and "restore" not in refusal
    assert store.read_bytes() == before
    assert store_mode(vault, "rollback", "--dry-run", operator=False) == 1
    assert "VAULT_STORE_NOT_ACTIVE" in capsys.readouterr().err


def test_a_replica_that_cannot_be_read_leaves_the_other_state_roots_unknown(vault, capsys, tmp_path):  # noqa: F811
    """A half-synced replica after which the command calls the files the pages, while another state root holds them."""
    replica.replica_path(vault).write_bytes(b"half a file")
    for refusal in _refusals(vault, capsys, tmp_path / "export"):
        assert refusal.startswith("VAULT_STORE_NOT_ACTIVE")
        assert "cannot tell whether another state root holds the pages" in refusal
        assert "files are its pages" not in refusal and "Start the service" not in refusal


def test_a_store_that_a_newer_release_wrote_is_not_to_be_restored(vault, capsys, tmp_path):  # noqa: F811
    """An owner who runs the rollback with an older release, reads "restore from your backup", and loses the rows
    that only the newer store holds."""
    assert migrate_apply(vault) == 0
    copy = replica.replica_path(vault)
    published = copy.read_bytes()
    assert rollback_apply(vault, tmp_path / "export") == 0
    copy.write_bytes(published)
    with closing(sqlite3.connect(connection.store_path(vault))) as store, store:
        store.execute("UPDATE store_meta SET value = '999' WHERE key = ?", (schema.META_SCHEMA_VERSION,))
    for refusal in _refusals(vault, capsys, tmp_path / "again"):
        assert refusal.startswith("COLLECTION_STORE_SCHEMA_NEWER")
        assert "with the Evermatter release that wrote the store" in refusal
        assert "restore" not in refusal


# --- the way on that a refusal names ------------------------------------------------------------


def test_a_rollback_onto_an_earlier_export_names_the_way_on(vault, capsys, tmp_path, monkeypatch):  # noqa: F811
    """A refusal that only says "must be new or empty": the owner deletes the first export, which holds the only
    copy of the edit that the stopped rollback replaced."""
    assert migrate_apply(vault) == 0
    stored = (vault / ALPHA).read_bytes()
    (vault / ALPHA).write_bytes(PERSON)

    def stop(*_arguments, **_options):
        raise RuntimeError("stopped before the store commit")

    with monkeypatch.context() as stopping:
        stopping.setattr(rollback, "_drop_store_mode", stop)
        with pytest.raises(RuntimeError, match="stopped before the store commit"):
            rollback_apply(vault, tmp_path / "first", "--export-held")
    assert (vault / ALPHA).read_bytes() == stored and mode.store_mode_active(vault)
    capsys.readouterr()

    assert rollback_apply(vault, tmp_path / "first", "--export-held") == 1
    refusal = capsys.readouterr().err
    assert "VAULT_STORE_EXPORT_DESTINATION" in refusal
    assert "Give --export-to a new directory" in refusal and "keep the earlier one" in refusal

    assert rollback_apply(vault, tmp_path / "second", "--export-held") == 0, capsys.readouterr().err
    assert (vault / ALPHA).read_bytes() == stored
    assert (tmp_path / "first/held" / ALPHA).read_bytes() == PERSON
    assert not (tmp_path / "second/held" / ALPHA).exists()


def test_an_edit_alone_is_not_called_a_rename(vault, capsys, tmp_path):  # noqa: F811
    """A person who only edited a page, and who looks for a rename that the refusal speaks of."""
    assert migrate_apply(vault) == 0
    (vault / ALPHA).write_bytes(PERSON)
    capsys.readouterr()
    assert rollback_apply(vault, tmp_path / "export") == 1
    refusal = capsys.readouterr().err
    assert "VAULT_STORE_HELD_ITEMS" in refusal and ALPHA in refusal and "--export-held" in refusal
    assert "rename" not in refusal and "old name" not in refusal


@pytest.mark.parametrize("way", ["name put back", "taken in by the store", "both kept"])
def test_a_page_renamed_before_the_rollback_can_keep_one_name(vault, capsys, tmp_path, way):  # noqa: F811
    """A refusal whose one remedy brings the old name back beside the new one and does not say so."""
    assert migrate_apply(vault) == 0
    body = (vault / BETA).read_bytes()
    renamed = (vault / BETA).with_name("Beacon.md")
    (vault / BETA).rename(renamed)
    capsys.readouterr()

    assert rollback_apply(vault, tmp_path / "refused") == 1
    refusal = capsys.readouterr().err
    assert "VAULT_STORE_HELD_ITEMS" in refusal and BETA in refusal
    assert "If you renamed a page, it comes back under its old name" in refusal

    if way == "name put back":
        renamed.rename(vault / BETA)
    elif way == "taken in by the store":  # what a service start does with the files that changed while it was down
        with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
            store_work = CollectionWriter(vault, handle)
            importer.Importer(vault, run=lambda work: work(store_work)).sweep()
    export = tmp_path / "export"
    assert rollback_apply(vault, export, *(["--export-held"] if way == "both kept" else [])) == 0, (
        capsys.readouterr().err)
    left = {path for path in (vault / BETA, renamed) if path.exists()}
    assert left == {"name put back": {vault / BETA}, "taken in by the store": {renamed},
                    "both kept": {vault / BETA, renamed}}[way]
    assert {path.read_bytes() for path in left} == {body}
    if way == "both kept":
        assert json.loads((export / "export.json").read_text())["held_deletes"] == [BETA]


# --- the sweep ----------------------------------------------------------------------------------

#: The files' durable steps that Python announces before it takes them. The two that it does not announce, the
#: no-replace rename and the store's commits, are wrapped below. A folder flush changes nothing that a killed
#: process leaves behind: only a power loss does.
_FILE_STEPS = frozenset({"os.rename", "os.link", "os.symlink", "os.remove", "os.mkdir", "os.rmdir", "os.truncate"})
#: The tests that share the sweep. Each takes every n-th step.
PARTS = 4
#: The fewest stops of one test, somewhat below what a rollback of this vault takes. A sweep that no longer sees its
#: steps, because Python or the rollback takes them in another way, would else pass after a few stops.
FEWEST_STOPS = 25


def _stop_before_step(number):
    """End this process before its durable step ``number``; the first step is 1."""
    from evermatter import _held_fs_posix

    taken = [0]

    def step():
        taken[0] += 1
        if taken[0] == number:
            kill_self()

    def announced(event, _arguments):
        if event in _FILE_STEPS:
            step()

    native = _held_fs_posix._RENAMEAT2

    def renameat2(*arguments):
        step()
        return native(*arguments)

    def traced(statement):
        if statement.lstrip().upper().startswith(("COMMIT", "VACUUM")):
            step()

    class Counted(connection._CONNECTION_FACTORY):
        def __init__(self, *arguments, **options):
            super().__init__(*arguments, **options)
            self.set_trace_callback(traced)

    _held_fs_posix._RENAMEAT2 = renameat2
    connection._CONNECTION_FACTORY = Counted
    sys.addaudithook(announced)


def _forked(work) -> int:
    """Run ``work`` in a copy of this process and return its exit code."""
    child = os.fork()
    if child == 0:
        try:
            work()
            os._exit(0)
        except BaseException:  # noqa: BLE001 - the copy must never return into its parent's code
            traceback.print_exc()
            os._exit(1)
    return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])


def _command(root, export):
    """The owner's command: how it ended, and the remedy that a refusal printed."""
    try:
        with library_scope():
            done = rollback.apply_route(root, export_to=export, why="drill", export_held=True, rebuild=False)
        return done["status"], None
    except (OpError, connection.CollectionStoreError, HeldFsError) as error:
        return error.code, getattr(error, "remediation", None)


def _files(root):
    """The vault's files with their bytes, apart from the replica's own folder, the trash, and what a kill leaves
    of the file system check that each process makes first, whose names every vault scan skips."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*"))
            if path.is_file() and not is_probe_entry(path.name)
            and not {"_Collections", "_trash"} & set(path.relative_to(root).parts)}


def _left_in_the_store(root):
    """Whether the store file keeps the room of dropped pages, and whether it still records an unfinished swap or
    clean-up."""
    with closing(connection._open_read_only(connection.store_path(root), 5000)[0]) as store:
        free = store.execute("PRAGMA freelist_count").fetchone()[0]
        pending = store.execute("SELECT 1 FROM store_meta WHERE key = ?", (replica._PENDING,)).fetchone()
    return free > 0, pending is not None or owes_a_clean_up(root)


def _again(root, exports, expected, found):
    """Run the same command after a stop, follow what it prints, and record what does not hold."""
    problems = []
    found["state"], found["replica"] = mode.state(root), marker.read_replica(root).state
    found["keeps_room"] = freed = _left_in_the_store(root)[0]
    if found["state"] != mode.STORE_MODE:
        availability.require_servable(root)
    first, second = exports
    answer, remedy = _command(root, first)
    found["same_command"] = answer
    if answer == "VAULT_STORE_EXPORT_DESTINATION":
        if not remedy:
            problems.append("the refusal of a used export directory names no way on")
        answer, remedy = _command(root, second)
    elif answer == "VAULT_STORE_NOT_ACTIVE" and found["replica"] == marker.CLEAR:
        # What is left is the clean-up of the swap, which the service start that the refusal names runs.
        if freed:
            problems.append("the store file keeps the room of the pages that it dropped")
        with library_scope():
            admit_once(root)
        answer = "rolled-back"
    if answer != "rolled-back":
        problems.append(f"the command does not finish: {answer}")
    if (mode.state(root), marker.read_replica(root).state) != (mode.FILE_MODE, marker.CLEAR):
        problems.append(f"left {mode.state(root)} with a replica that is {marker.read_replica(root).state}")
    if any(_left_in_the_store(root)) or list(replica.replica_path(root).parent.glob(f"{replica.WORKSPACE_PREFIX}*")):
        problems.append("the rollback's own clean-up is not finished")
    files = _files(root)
    kept = set(files.values()) | {path.read_bytes() for place in (root, *exports) if place.exists()
                                  for path in place.rglob("*") if path.is_file()}
    problems += [f"lost {name}" for name, body in (("the edit", PERSON), ("the vacated edit", VACATED))
                 if body not in kept]
    slots = set()
    for summary in (export / "export.json" for export in exports):
        if summary.exists():
            slots |= set(json.loads(summary.read_text())["pages_custody"].values())
    problems += [f"{rel} differs" for rel in expected if files.get(rel) != expected[rel]]
    problems += [f"{rel} is left over" for rel in files.keys() - expected.keys() - slots]
    found["problems"] = problems


def _sweep(environment, released, base, part, answer):
    """Stop the rollback of one vault before every ``PARTS``-th durable step, from ``part`` on."""
    _as_the_owners_process(environment, released)
    connection.load_store_libraries()
    root, before = base / "vault", base / "before"
    placed = ("vault", "state", "lease-service")
    exports = (base / "first", base / "second")
    for name in placed:
        if (base / name).exists():
            shutil.copytree(base / name, before / name, symlinks=True)

    def restored():
        for path in (*(base / name for name in placed), *exports):
            shutil.rmtree(path, ignore_errors=True)
        for path in before.iterdir():
            shutil.copytree(path, base / path.name, symlinks=True)
        lease_ended()

    def lease_ended():  # a killed owner keeps its lease until it expires, which this need not wait for
        with closing(sqlite3.connect(base / "coordinator.sqlite", timeout=30)) as leases, leases:
            leases.execute("UPDATE leases SET holder = NULL, expires_at = NULL")

    def recorded(work, path):
        found: dict = {}
        code = _forked(lambda: (work(found), path.write_text(json.dumps(found))))
        return json.loads(path.read_text()) if code == 0 else {"problems": [f"the next run ended with {code}"]}

    restored()
    reference = base / "expected"
    assert _forked(lambda: _finish_once(root, exports[0], reference)) == 0
    expected = {path.relative_to(reference).as_posix(): path.read_bytes()
                for path in reference.rglob("*") if path.is_file()}
    stops = []
    for number in range(1 + part, 100_000, PARTS):
        restored()

        def stopped(number=number):
            _stop_before_step(number)
            _command(root, exports[0])

        code = _forked(stopped)
        if code == 0:
            break  # the rollback ended before this step, so each earlier one of this part was stopped once
        lease_ended()
        found = recorded(lambda found: _again(root, exports, expected, found), base / "found.json")
        stops.append({"step": number, "code": code, **found})
    answer.write_text(json.dumps(stops))


def _finish_once(root, export, reference):
    """The files that a rollback which nothing stops leaves in the vault."""
    status, remedy = _command(root, export)
    assert status == "rolled-back", (status, remedy)
    for rel, body in _files(root).items():
        path = reference / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)


@pytest.mark.timeout(400)
@pytest.mark.skipif(sys.platform != "linux", reason="the sweep forks, and wraps Linux's no-replace rename")
@pytest.mark.parametrize("part", range(PARTS))
def test_a_rollback_stopped_before_any_durable_step_is_finished_by_its_own_command(vault, tmp_path, part):  # noqa: F811
    """A stop after which the same command refuses without a working way on, loses a person's words, leaves the
    vault half in store mode, or leaves files that a rollback which nothing stops does not leave."""
    assert migrate_apply(vault) == 0
    queue_change(vault, puts=(write.PagePut(GAMMA, QUEUED),))
    (vault / ALPHA).write_bytes(PERSON)
    (vault / BETA).write_bytes(VACATED)
    queue_change(vault, deletes=(write.PageDelete(BETA),))
    answer = tmp_path / "stops.json"
    child = multiprocessing.get_context("spawn").Process(
        target=_sweep, args=({**os.environ, OPERATOR: OPERATOR_SECRET}, RELEASED, tmp_path, part, answer))
    child.start()
    child.join(360)  # a loaded host takes several times what a free one takes
    if child.is_alive():
        child.kill()
        child.join()
        pytest.fail("the sweep did not end")
    assert child.exitcode == 0
    stops = json.loads(answer.read_text())
    assert [stop for stop in stops if stop["problems"] or stop["code"] != KILLED] == []
    assert len(stops) >= FEWEST_STOPS, "the sweep must stop the rollback at most of its steps"
    assert stops[0]["state"] == mode.STORE_MODE, "the sweep must begin before the vault leaves store mode"
    assert (stops[-1]["state"], stops[-1]["replica"]) == (mode.FILE_MODE, marker.CLEAR), (
        "the sweep must reach the steps after the replica's publication")
