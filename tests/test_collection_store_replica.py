"""Replica outcomes survive real filesystem and bookkeeping interruptions."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing, contextmanager
from contextvars import Context
from pathlib import Path

import pytest

from evermatter import held_fs, reserved_paths, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store import authority, connection, replica, schema, snapshot, tokens
from evermatter.kbdir import kb_dirname


@pytest.fixture
def store(tmp_path: Path):
    root = tmp_path / "vault"
    root.mkdir()
    (root / kb_dirname()).mkdir()
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as writer:
        yield root, writer


def _publish(root, writer, **kwargs):
    return replica.publish_replica(
        root, writer, authority_check=lambda: True, deadline=time.monotonic() + 10, **kwargs
    )


def _metadata(writer):
    return dict(writer.connection.execute("SELECT key,value FROM store_meta"))


def _commit(writer):
    metadata = _metadata(writer)
    sequence = int(metadata[schema.META_COMMIT_SEQ]) + 1
    event = "a" * 64
    head = tokens.store_head_hash(metadata.get(schema.META_STORE_HEAD_HASH), sequence, event)
    with writer.transaction() as conn:
        conn.execute(
            "INSERT INTO txns(txn_id,transition_id,collection_id,operation,generation_before,"
            "generation_after,actor,why,receipt_json,committed_at,event_hash,commit_seq,"
            "store_head_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                sequence,
                f"{sequence:024x}",
                "00000000-0000-4000-8000-000000000001",
                "append",
                sequence - 1,
                sequence,
                "owner",
                "invented",
                "{}",
                "2026-10-04T00:00:00Z",
                event,
                sequence,
                head,
            ),
        )
    return sequence, head


def test_first_and_successive_publish_are_reopenable_business_snapshots(store):
    root, writer = store
    target = replica.replica_path(root)
    for sequence in range(2):
        expected = _commit(writer) if sequence else (0, None)
        result = _publish(root, writer)
        assert target.is_file()
        assert result.status == "published"
        assert (result.commit_seq, result.head_hash) == expected
        with closing(connection.open_reader(target)) as reader:
            assert reader.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert reader.execute("PRAGMA journal_mode").fetchone() == ("delete",)
            copied = dict(reader.execute("SELECT key,value FROM store_meta"))
            assert (
                int(copied[schema.META_COMMIT_SEQ]),
                copied.get(schema.META_STORE_HEAD_HASH),
            ) == expected
        metadata = _metadata(writer)
        assert (
            int(metadata[schema.META_COMMIT_SEQ]),
            metadata.get(schema.META_STORE_HEAD_HASH),
        ) == expected
        assert (
            metadata[schema.META_LAST_PUBLISHED_REPLICA_SHA256]
            == hashlib.sha256(target.read_bytes()).hexdigest()
        )
        assert schema.META_PENDING_REPLICA_PUBLICATION not in metadata
        digest = metadata[schema.META_LAST_PUBLISHED_REPLICA_SHA256]
        assert _publish(root, writer).status == "published"
        assert hashlib.sha256(target.read_bytes()).hexdigest() == digest
        assert not any(
            target.with_name(target.name + suffix).exists()
            for suffix in ("-wal", "-shm", "-journal")
        )



def test_publication_holds_while_two_kept_workspaces_stay_and_resumes_once_they_go(store):
    """Each hard death keeps a workspace that can hold a store copy. Without the cap, a crash loop
    allocates one more per restart until the disk fills."""
    root, writer = store
    assert _publish(root, writer).status == "published"
    collections = replica.replica_path(root).parent
    kept = [collections / f"{replica.WORKSPACE_PREFIX}{letter * 32}" for letter in "ab"]
    for workspace in kept:
        workspace.mkdir()
        (workspace / "stage.sqlite").write_bytes(b"an unproved copy")
    expected = _commit(writer)

    held = _publish(root, writer)

    assert held.status == "held"
    assert all(workspace.name in held.reason for workspace in kept)
    assert sorted(path for path in collections.iterdir() if path.name.startswith(replica.WORKSPACE_PREFIX)) == kept
    assert schema.META_PENDING_REPLICA_PUBLICATION not in _metadata(writer)
    for workspace in kept:
        shutil.rmtree(workspace)
    resumed = _publish(root, writer)
    assert (resumed.status, resumed.commit_seq, resumed.head_hash) == ("published", *expected)
    # A hold left on record would keep doctor warning after publication resumed.
    assert schema.META_REPLICA_PUBLICATION_HELD not in _metadata(writer)


def test_empty_prefixed_folders_and_stray_files_do_not_hold_publication(store):
    """A copy that died before it staged anything leaves an empty folder. Counting it, or a file that
    only shares the prefix, held publication at two folders that hold no store copy."""
    root, writer = store
    assert _publish(root, writer).status == "published"
    collections = replica.replica_path(root).parent
    empty = [collections / f"{replica.WORKSPACE_PREFIX}{letter * 32}" for letter in "ab"]
    for workspace in empty:
        workspace.mkdir()
    stray = collections / f"{replica.WORKSPACE_PREFIX}{'c' * 32}"
    stray.write_bytes(b"not a workspace")
    expected = _commit(writer)

    resumed = _publish(root, writer)

    assert (resumed.status, resumed.commit_seq, resumed.head_hash) == ("published", *expected)
    assert not any(workspace.exists() for workspace in empty)
    assert stray.read_bytes() == b"not a workspace"
    assert schema.META_REPLICA_PUBLICATION_HELD not in _metadata(writer)


def test_folders_whose_only_entry_is_an_empty_stage_do_not_hold_publication(store):
    """SQLite's rollback of a copy that failed before its commit truncates the stage to zero bytes. No
    content proves such a stage, so two of them held publication until the owner deleted them by hand."""
    root, writer = store
    assert _publish(root, writer).status == "published"
    collections = replica.replica_path(root).parent
    rolled_back = [collections / f"{replica.WORKSPACE_PREFIX}{letter * 32}" for letter in "ab"]
    for workspace in rolled_back:
        workspace.mkdir()
        (workspace / f"{snapshot._PREFIX}{workspace.name[-32:]}.sqlite").write_bytes(b"")
    expected = _commit(writer)

    resumed = _publish(root, writer)

    assert (resumed.status, resumed.commit_seq, resumed.head_hash) == ("published", *expected)
    assert not any(workspace.exists() for workspace in rolled_back)
    assert schema.META_REPLICA_PUBLICATION_HELD not in _metadata(writer)


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires unprivileged POSIX permissions")
def test_empty_stages_that_cannot_be_removed_stay_without_stopping_publication(store):
    """Defect: a refused removal of a lone empty stage, as in a read-only folder or while another handle holds it on
    Windows, escaped the publication, so every attempt failed and the vault's copy stopped following the store.
    Two of them must not hold it either: they hold no bytes, and a create's check would let it through."""
    root, writer = store
    assert _publish(root, writer).status == "published"
    collections = replica.replica_path(root).parent
    workspaces = [collections / f"{replica.WORKSPACE_PREFIX}{letter * 32}" for letter in "ab"]
    for workspace in workspaces:
        workspace.mkdir()
        (workspace / f"{snapshot._PREFIX}{workspace.name[-32:]}.sqlite").write_bytes(b"")
    expected = _commit(writer)
    for workspace in workspaces:
        workspace.chmod(0o555)
    try:
        published = _publish(root, writer)
    finally:
        for workspace in workspaces:
            workspace.chmod(0o755)

    assert (published.status, published.commit_seq, published.head_hash) == ("published", *expected)
    assert all(any(workspace.iterdir()) for workspace in workspaces)
    assert schema.META_REPLICA_PUBLICATION_HELD not in _metadata(writer)


def test_a_hold_that_an_earlier_release_recorded_for_empty_stages_lifts_at_the_next_attempt(store, monkeypatch):
    """A retry that finds the recorded folders still named skips settlement, so on a store that an earlier
    release held for empty stages, the attempt that would remove them never ran."""
    root, writer = store
    assert _publish(root, writer).status == "published"
    collections = replica.replica_path(root).parent
    rolled_back = [collections / f"{replica.WORKSPACE_PREFIX}{letter * 32}" for letter in "ab"]
    for workspace in rolled_back:
        workspace.mkdir()
        (workspace / f"{snapshot._PREFIX}{workspace.name[-32:]}.sqlite").write_bytes(b"")
    expected = _commit(writer)
    with monkeypatch.context() as earlier_release:
        earlier_release.setattr(replica, "_empty_stage", lambda *args, **kwargs: False)
        assert _publish(root, writer).status == "held"
    assert schema.META_REPLICA_PUBLICATION_HELD in _metadata(writer)

    # A create asks this before it writes; the next attempt removes these folders, so it must not refuse.
    assert replica.standing_hold(root, writer.connection) is None
    # Nor may doctor tell the owner to delete them by hand.
    from evermatter import doctor

    assert "held" not in doctor._check_kept_replica_workspaces(root).details
    resumed = _publish(root, writer)

    assert (resumed.status, resumed.commit_seq, resumed.head_hash) == ("published", *expected)
    assert not any(workspace.exists() for workspace in rolled_back)
    assert schema.META_REPLICA_PUBLICATION_HELD not in _metadata(writer)


#: Fills a stage as a publication does and dies in the middle, once some pages have left SQLite's small cache.
_KILLED_COPY = """
import os, signal, sqlite3, sys
from evermatter.collection_store import snapshot

source, stage = sys.argv[1:]
destination = sqlite3.connect(f"file:{stage}?mode=rw", uri=True, isolation_level=None)
destination.execute("PRAGMA main.journal_mode=MEMORY")
destination.execute("PRAGMA main.cache_size=5")

def check():
    if os.path.getsize(stage) > 8192:
        os.kill(os.getpid(), signal.SIGKILL)

snapshot._collection_fill(source)(destination, check, check)
"""


@pytest.mark.skipif(os.name != "posix", reason="requires a POSIX kill")
def test_copies_that_a_kill_left_half_written_go_at_the_next_attempt(store):
    """Defect: a process killed while it copied the store left its half copy in the vault. Nothing proves such a
    stage, so it stayed for good, and a second one stopped the vault's copy from following the store."""
    root, writer = store
    assert _publish(root, writer).status == "published"
    collections = replica.replica_path(root).parent
    killed = [collections / f"{replica.WORKSPACE_PREFIX}{letter * 32}" for letter in "ab"]
    for workspace in killed:
        workspace.mkdir()
        stage = workspace / f"{snapshot._PREFIX}{workspace.name[-32:]}.sqlite"
        stage.touch()
        died = subprocess.run(
            [sys.executable, "-c", _KILLED_COPY, str(connection.store_path(root)), str(stage)],
            capture_output=True, text=True, timeout=60)
        assert died.returncode == -9, died.stderr
        assert stage.stat().st_size > 8192 and [entry.name for entry in workspace.iterdir()] == [stage.name]
    expected = _commit(writer)

    resumed = _publish(root, writer)

    assert (resumed.status, resumed.commit_seq, resumed.head_hash) == ("published", *expected)
    assert not any(workspace.exists() for workspace in killed)
    assert schema.META_REPLICA_PUBLICATION_HELD not in _metadata(writer)


def test_a_stage_with_one_byte_in_its_first_page_stays(store):
    """Only a wholly blank first page shows that no store was ever finished in the file."""
    root, writer = store
    assert _publish(root, writer).status == "published"
    workspace = replica.replica_path(root).parent / f"{replica.WORKSPACE_PREFIX}{'a' * 32}"
    workspace.mkdir()
    stage = workspace / f"{snapshot._PREFIX}{'a' * 32}.sqlite"
    content = b"\0" * 4095 + b"!" + b"\0" * 4096
    stage.write_bytes(content)
    _commit(writer)

    assert _publish(root, writer).status == "published"

    assert stage.read_bytes() == content


def test_an_empty_stage_beside_its_journal_and_a_stage_with_bytes_still_hold_publication(store):
    """A rollback journal can restore a stage's pages, and a stage with bytes may be a store copy that no
    content proves: removing either could lose the only copy of what it holds."""
    root, writer = store
    assert _publish(root, writer).status == "published"
    collections = replica.replica_path(root).parent
    journalled = collections / f"{replica.WORKSPACE_PREFIX}{'a' * 32}"
    journalled.mkdir()
    stage = journalled / f"{snapshot._PREFIX}{'a' * 32}.sqlite"
    stage.write_bytes(b"")
    stage.with_name(stage.name + "-journal").write_bytes(b"pages the rollback restores")
    filled = collections / f"{replica.WORKSPACE_PREFIX}{'b' * 32}"
    filled.mkdir()
    (filled / f"{snapshot._PREFIX}{'b' * 32}.sqlite").write_bytes(b"an unproved copy")
    _commit(writer)

    held = _publish(root, writer)

    assert held.status == "held"
    assert sorted(path.name for path in journalled.iterdir()) == [stage.name, stage.name + "-journal"]
    assert (filled / f"{snapshot._PREFIX}{'b' * 32}.sqlite").read_bytes() == b"an unproved copy"
    assert schema.META_REPLICA_PUBLICATION_HELD in _metadata(writer)
    assert replica.standing_hold(root, writer.connection) == held.reason


def test_publication_resumes_once_an_owner_empties_a_held_folder(store):
    """The held retry compared folder names only, so a folder whose owner deleted its files but kept
    the folder held publication until the replica itself changed."""
    root, writer = store
    assert _publish(root, writer).status == "published"
    collections = replica.replica_path(root).parent
    held = [collections / f"{replica.WORKSPACE_PREFIX}{letter * 32}" for letter in "ab"]
    for workspace in held:
        workspace.mkdir()
        (workspace / "stage.sqlite").write_bytes(b"an unproved copy")
    _commit(writer)
    assert _publish(root, writer).status == "held"
    (held[0] / "stage.sqlite").unlink()
    expected = _commit(writer)

    resumed = _publish(root, writer)

    assert (resumed.status, resumed.commit_seq, resumed.head_hash) == ("published", *expected)
    assert not held[0].exists()


def test_a_held_retry_skips_the_replica_hash_until_the_replica_changes(store, monkeypatch):
    """A held publication retries each minute for as long as the entries stay. Hashing the whole replica
    each time reads it end to end every minute; skipping the hash after the replica changed would hide
    a foreign copy."""
    root, writer = store
    assert _publish(root, writer).status == "published"
    collections = replica.replica_path(root).parent
    for letter in "ab":
        workspace = collections / f"{replica.WORKSPACE_PREFIX}{letter * 32}"
        workspace.mkdir()
        (workspace / "stage.sqlite").write_bytes(b"an unproved copy")
    _commit(writer)
    assert _publish(root, writer).status == "held"
    hashed = []
    file_sha256 = snapshot._file_sha256
    monkeypatch.setattr(snapshot, "_file_sha256", lambda *args: hashed.append(args) or file_sha256(*args))

    assert _publish(root, writer).status == "held"
    assert hashed == []

    replica.replica_path(root).write_bytes(b"a foreign copy")
    assert _publish(root, writer).status == "diverged"


def test_doctor_reports_the_hold_that_publication_recorded(store):
    """Doctor listed only folders that nothing touched for an hour, so it passed while fresh folders
    held publication."""
    from evermatter import doctor

    root, writer = store
    assert _publish(root, writer).status == "published"
    collections = replica.replica_path(root).parent
    folder = collections / f"{replica.WORKSPACE_PREFIX}{'a' * 32}"
    folder.mkdir()
    (folder / "stage.sqlite").write_bytes(b"y" * 3)
    other = collections / f"{replica.WORKSPACE_PREFIX}{'b' * 32}"
    other.mkdir()
    (other / "stage.sqlite").write_bytes(b"x" * 10)
    _commit(writer)
    assert _publish(root, writer).status == "held"

    check = doctor._check_kept_replica_workspaces(root)

    assert check is not None and check.status == "warn", check
    assert check.message.startswith("Collection replica publication is held")
    assert check.details["held"]["entries"] == [
        {"path": folder.relative_to(root).as_posix(), "bytes": 3},
        {"path": other.relative_to(root).as_posix(), "bytes": 10},
    ]
    shutil.rmtree(other)
    assert doctor._check_kept_replica_workspaces(root).status == "pass"


@pytest.mark.parametrize("concurrent", [False, True])
def test_a_new_lease_epoch_is_published_without_a_business_commit(store, concurrent):
    root, writer = store
    with writer.transaction() as conn:
        conn.execute("INSERT INTO store_meta VALUES (?,?)", (schema.META_LEASE_EPOCH, "3"))
    assert _publish(root, writer).status == "published"
    with writer.transaction() as conn:
        conn.execute("UPDATE store_meta SET value=? WHERE key=?", ("4", schema.META_LEASE_EPOCH))

    if concurrent:
        @contextmanager
        def step(_patience, _cancelled):
            yield writer, lambda: True

        result = replica.publish_replica_concurrently(
            root, step=step, deadline=time.monotonic() + 10
        )
    else:
        result = _publish(root, writer)

    assert result.status == "published"
    assert (result.commit_seq, result.head_hash) == (0, None)
    with closing(connection.open_reader(replica.replica_path(root))) as reader:
        assert reader.execute(
            "SELECT value FROM store_meta WHERE key=?", (schema.META_LEASE_EPOCH,)
        ).fetchone() == ("4",)


def test_concurrent_staging_refuses_a_replaced_workspace_before_allocating(store, monkeypatch):
    root, writer = store
    target = replica.replica_path(root)
    assert _publish(root, writer).status == "published"
    prior = target.read_bytes()
    _commit(writer)
    original = snapshot.staged_collection_snapshot
    replacement = None

    @contextmanager
    def replace_workspace(*args, **kwargs):
        nonlocal replacement
        replacement = kwargs["directory"]
        replacement.rename(replacement.with_name("retained-workspace"))
        replacement.mkdir()
        (replacement / "foreign.txt").write_bytes(b"foreign input")
        with original(*args, **kwargs) as artifact:
            yield artifact

    @contextmanager
    def step(_patience, _cancelled):
        yield writer, lambda: True

    monkeypatch.setattr(snapshot, "staged_collection_snapshot", replace_workspace)
    result = replica.publish_replica_concurrently(root, step=step, deadline=time.monotonic() + 10)
    assert result.status == "retry_pending" and replacement is not None
    assert {path.name for path in replacement.iterdir()} == {"foreign.txt"}
    assert (replacement / "foreign.txt").read_bytes() == b"foreign input"
    assert target.read_bytes() == prior


def test_concurrent_stage_publication_invalidates_an_inventory_built_after_prepare(store, monkeypatch):
    root, writer = store
    original = snapshot.staged_collection_snapshot

    @contextmanager
    def stage_after_inventory(*args, **kwargs):
        # A standby inventory runs without the publisher's owner authority.
        standalone = Context()
        standalone.run(reserved_paths.invalidate_identity_catalogue, root)
        inventory = standalone.run(reserved_paths._baseline_identity_catalogue, root)
        assert inventory.generation is not None
        assert standalone.run(reserved_paths.revalidate_identity_catalogue_generation, root)
        with original(*args, **kwargs) as artifact:
            assert inventory.descriptor_for(artifact.file_identity) is None
            published = reserved_paths._published_identity_catalogue(root)
            assert published.descriptor_for(artifact.file_identity) == reserved_paths.REPLICA_DESCRIPTOR_ID
            # A standby runs in another process and sees only the shared token, which moved past its inventory.
            state_dir = writer_lease.active_manager().config.state_dir
            assert writer_lease._read_reserved_identity_generation(state_dir, root) != inventory.generation
            yield artifact

    @contextmanager
    def step(_patience, _cancelled):
        yield writer, lambda: True

    monkeypatch.setattr(snapshot, "staged_collection_snapshot", stage_after_inventory)
    result = replica.publish_replica_concurrently(root, step=step, deadline=time.monotonic() + 10)
    assert result.status == "published"


def test_replica_never_publishes_bytes_changed_during_validation(store, monkeypatch):
    root, writer = store
    target = replica.replica_path(root)
    assert _publish(root, writer).status == "published"
    prior = target.read_bytes()
    _commit(writer)
    validate = snapshot._validate
    changed = False

    def change_after_validation(conn, check, **kwargs):
        nonlocal changed
        metadata = validate(conn, check, **kwargs)
        path = Path(conn.execute("PRAGMA database_list").fetchone()[2])
        with path.open("r+b") as file:
            file.write(b"!")
        changed = True
        return metadata

    monkeypatch.setattr(snapshot, "_validate", change_after_validation)
    result = _publish(root, writer)
    assert changed and result.status == "retry_pending"
    assert target.read_bytes() == prior


@pytest.mark.parametrize("concurrent", [False, True])
def test_matching_installed_copy_retires_the_still_owned_redundant_stage(
    store, monkeypatch, concurrent
):
    root, writer = store
    target = replica.replica_path(root)
    original = snapshot.staged_collection_snapshot
    workspace = None

    @contextmanager
    def matching_copy_arrives(*args, **kwargs):
        nonlocal workspace
        with original(*args, **kwargs) as artifact:
            workspace = artifact.path.parent
            target.write_bytes(artifact.path.read_bytes())
            yield artifact

    monkeypatch.setattr(snapshot, "staged_collection_snapshot", matching_copy_arrives)
    if concurrent:
        @contextmanager
        def step(_patience, _cancelled):
            yield writer, lambda: True

        result = replica.publish_replica_concurrently(
            root, step=step, deadline=time.monotonic() + 10
        )
    else:
        result = _publish(root, writer)
    assert result.status == "published", result
    assert (result.commit_seq, result.head_hash) == (0, None)
    assert not workspace.exists()
    metadata = _metadata(writer)
    assert schema.META_PENDING_REPLICA_PUBLICATION not in metadata
    assert metadata[schema.META_LAST_PUBLISHED_REPLICA_SHA256] == hashlib.sha256(
        target.read_bytes()
    ).hexdigest()
    with closing(connection.open_reader(target)) as reader:
        assert reader.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def test_a_stage_stopped_by_a_busy_gate_is_retired_once_the_gate_frees(store, monkeypatch):
    from evermatter.writer_lease import active_manager

    root, writer = store
    assert _publish(root, writer).status == "published"
    _commit(writer)
    original = snapshot.staged_collection_snapshot
    manager = active_manager()
    held, release = threading.Event(), threading.Event()
    stages = []

    def inventory_scan():
        with manager.reserved_identity_guard(root, domains={reserved_paths.REPLICA_DESCRIPTOR_ID}, exclusive=True):
            held.set()
            release.wait(10)

    scanner = threading.Thread(target=inventory_scan)

    @contextmanager
    def scan_starts_after_the_copy(*args, **kwargs):
        with original(*args, **kwargs) as artifact:
            stages.append(artifact.path)
            scanner.start()
            assert held.wait(5)
            yield artifact

    @contextmanager
    def step(_patience, _cancelled):
        yield writer, lambda: True

    monkeypatch.setattr(snapshot, "staged_collection_snapshot", scan_starts_after_the_copy)
    try:
        result = replica.publish_replica_concurrently(root, step=step, deadline=time.monotonic() + 10)
        assert result.status == "retry_pending"
        # The scan excludes name changes, so the full copy waits at its name.
        assert stages[0].is_file()
    finally:
        release.set()
        scanner.join(10)
    monkeypatch.setattr(snapshot, "staged_collection_snapshot", original)

    result = replica.publish_replica_concurrently(root, step=step, deadline=time.monotonic() + 10)
    assert result.status == "published", result
    assert not stages[0].parent.exists()
    assert not list(replica.replica_path(root).parent.glob(".exomem-collection-replica-work-*"))


def _filesystem_type(root):
    with held_fs.acquire(root).require() as filesystem:
        return type(filesystem)


def _recover(root, writer):
    return replica.recover_replica(
        root, writer, authority_check=lambda: True, deadline=time.monotonic() + 10
    )


@pytest.mark.parametrize("after_install", [False, True])
def test_install_crash_reopens_without_foreign_divergence(store, monkeypatch, after_install):
    root, writer = store
    target = replica.replica_path(root)
    filesystem_type = _filesystem_type(root)
    original = filesystem_type.rename
    rename_calls = []

    def interrupted(filesystem, source, parent, leaf, **kwargs):
        rename_calls.append((type(filesystem).__name__, leaf))
        if leaf == target.name and not after_install:
            raise SystemExit("crash before install")
        result = original(filesystem, source, parent, leaf, **kwargs)
        if leaf == target.name:
            raise SystemExit("crash after install")
        return result

    with monkeypatch.context() as injection:
        injection.setattr(filesystem_type, "rename", interrupted)
        started = time.monotonic()
        with pytest.raises(SystemExit):
            result = _publish(root, writer)
            pending = json.loads(
                _metadata(writer).get(schema.META_PENDING_REPLICA_PUBLICATION, "{}")
            )
            pytest.fail(
                f"Publication returned before the injected crash: {result!r}; "
                f"elapsed={time.monotonic() - started:.3f}s; "
                f"patched_class={filesystem_type.__name__}; renames={rename_calls!r}; "
                f"pending_phase={pending.get('phase')!r}"
            )
    metadata = _metadata(writer)
    assert schema.META_PENDING_REPLICA_PUBLICATION in metadata
    assert schema.META_LAST_PUBLISHED_REPLICA_SHA256 not in metadata
    assert target.exists() == after_install
    writer.close()
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as reopened:
        assert _publish(root, reopened).status == "published"
        assert schema.META_REPLICA_DIVERGENCE not in _metadata(reopened)
        with closing(connection.open_reader(target)) as reader:
            assert reader.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def test_displacement_crash_with_missing_stage_restores_predecessor_then_flushes_new_head(
    store, monkeypatch
):
    root, writer = store
    initial = _publish(root, writer)
    assert initial.status == "published", initial
    target = replica.replica_path(root)
    old_digest = hashlib.sha256(target.read_bytes()).hexdigest()
    expected = _commit(writer)
    filesystem_type = _filesystem_type(root)
    original = filesystem_type.rename

    def interrupted(filesystem, source, parent, leaf, **kwargs):
        result = original(filesystem, source, parent, leaf, **kwargs)
        if "replica-aside" in leaf:
            raise SystemExit("crash after displacement")
        return result

    with monkeypatch.context() as injection:
        injection.setattr(filesystem_type, "rename", interrupted)
        with pytest.raises(SystemExit):
            _publish(root, writer)
    pending = json.loads(_metadata(writer)[schema.META_PENDING_REPLICA_PUBLICATION])
    assert not target.exists()
    stage = target.parent / pending["workspace_leaf"] / pending["stage_leaf"]
    assert stage.exists()  # The durable intent owns scratch after the snapshot closes.
    stage.unlink()  # Reproduce recovery after the still-needed stage disappears.
    assert _metadata(writer)[schema.META_LAST_PUBLISHED_REPLICA_SHA256] == old_digest
    restored = _recover(root, writer)
    assert (restored.commit_seq, restored.head_hash) == (0, None)
    assert hashlib.sha256(target.read_bytes()).hexdigest() == old_digest
    result = _publish(root, writer)
    assert result.status == "published"
    assert (result.commit_seq, result.head_hash) == expected


def _killed_at(root, writer, monkeypatch, leaf_part, *, after):
    """A second publication whose process dies before or after it renames the leaf holding ``leaf_part``."""
    assert _publish(root, writer).status == "published"
    expected = _commit(writer)
    filesystem_type = _filesystem_type(root)
    original = filesystem_type.rename

    def interrupted(filesystem, source, parent, leaf, **kwargs):
        if leaf_part in leaf and not after:
            raise SystemExit("killed before the rename")
        result = original(filesystem, source, parent, leaf, **kwargs)
        if leaf_part in leaf:
            raise SystemExit("killed after the rename")
        return result

    with monkeypatch.context() as injection:
        injection.setattr(filesystem_type, "rename", interrupted)
        with pytest.raises(SystemExit):
            _publish(root, writer)
    pending = json.loads(_metadata(writer)[schema.META_PENDING_REPLICA_PUBLICATION])
    assert pending["phase"] == "ready"
    return expected, pending


def _restore_from_a_copy(root):
    """Put a copy of the vault and its state back at the same paths, as a restore does: every inode is new."""
    for held in (root, connection.store_path(root).parent):
        taken = held.with_name(held.name + ".taken")
        held.rename(taken)
        shutil.copytree(taken, held, symlinks=True)


@pytest.mark.parametrize(("leaf_part", "after"), [
    ("replica-aside", False), ("replica-aside", True), (connection.STORE_FILENAME, True)])
def test_a_copy_taken_during_a_publication_publishes_again_after_it_is_restored(
        store, monkeypatch, leaf_part, after):
    """Defect: the intent named the workspace by its inode, so each start of a restored cell refused."""
    root, writer = store
    (sequence, head), pending = _killed_at(root, writer, monkeypatch, leaf_part, after=after)
    writer.close()
    _restore_from_a_copy(root)

    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as restored:
        result = _publish(root, restored)
        assert (result.status, result.commit_seq, result.head_hash) == ("published", sequence, head), result
        kept = _metadata(restored)
    assert schema.META_REPLICA_DIVERGENCE not in kept and schema.META_PENDING_REPLICA_PUBLICATION not in kept
    target = replica.replica_path(root)
    assert not (target.parent / pending["workspace_leaf"]).exists()
    with closing(connection.open_reader(target)) as reader:
        assert reader.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def test_a_scan_beside_a_restored_publication_does_not_call_its_replica_lost(store, monkeypatch):
    """Defect: while a scan excludes name changes, the set-aside replica of a restored copy counted as gone, and the
    store recorded a divergence that only its owner can clear."""
    from evermatter.writer_lease import active_manager

    root, writer = store
    (sequence, _), _ = _killed_at(root, writer, monkeypatch, "replica-aside", after=True)
    writer.close()
    _restore_from_a_copy(root)
    held, release = threading.Event(), threading.Event()

    def inventory_scan():
        with active_manager().reserved_identity_guard(
                root, domains={reserved_paths.REPLICA_DESCRIPTOR_ID}, exclusive=True):
            held.set()
            release.wait(20)

    @contextmanager
    def step(_patience, _cancelled):
        yield restored, lambda: True

    scanner = threading.Thread(target=inventory_scan)
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as restored:
        scanner.start()
        try:
            assert held.wait(5)
            settled = replica.publish_replica_concurrently(
                root, step=step, deadline=time.monotonic() + 10, stage_new=False)
            assert settled.status == "retry_pending", settled
            assert schema.META_REPLICA_DIVERGENCE not in _metadata(restored)
        finally:
            release.set()
            scanner.join(10)
        result = _publish(root, restored)
        assert (result.status, result.commit_seq) == ("published", sequence), result


def test_a_restored_publication_whose_stage_holds_other_bytes_is_not_installed(store, monkeypatch):
    """The content proves a restored stage; the inode no longer does."""
    root, writer = store
    _, pending = _killed_at(root, writer, monkeypatch, "replica-aside", after=False)
    writer.close()
    _restore_from_a_copy(root)
    target = replica.replica_path(root)
    published = target.read_bytes()
    (target.parent / pending["workspace_leaf"] / pending["stage_leaf"]).write_bytes(b"other bytes")

    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as restored:
        assert _publish(root, restored).status == "diverged"
    assert target.read_bytes() == published


@pytest.mark.parametrize("read_only", [False, pytest.param(True, marks=pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="requires unprivileged POSIX permissions"
))])
def test_foreign_replacement_is_protected_and_business_writes_are_fenced(store, read_only):
    root, writer = store
    assert _publish(root, writer).status == "published"
    target = replica.replica_path(root)
    _commit(writer)
    target.write_bytes(b"foreign replica")
    if read_only:
        target.chmod(0o444)
        assert not os.access(target, os.W_OK)
    result = _publish(root, writer)
    assert result.status == "diverged"
    preserved = list(target.parent.glob(".foreign-*"))
    assert len(preserved) == 1
    assert preserved[0].read_bytes() == b"foreign replica"
    assert schema.META_REPLICA_DIVERGENCE in _metadata(writer)
    with pytest.raises(connection.CollectionStoreError, match="COLLECTION_STORE_DIVERGED"):
        _commit(writer)
    with closing(connection.open_reader(writer.path)) as reader:
        assert reader.execute("SELECT count(*) FROM txns").fetchone() == (1,)


@pytest.mark.parametrize("collision", ["target", "capture"])
def test_no_clobber_competitor_at_shared_install_or_capture_is_retained(
    store, monkeypatch, collision
):
    root, writer = store
    assert _publish(root, writer).status == "published"
    target = replica.replica_path(root)
    _commit(writer)
    filesystem_type = _filesystem_type(root)
    original = filesystem_type.rename
    injected = False

    def race(filesystem, source, parent, leaf, **kwargs):
        nonlocal injected
        if not injected and (
            (collision == "target" and leaf == target.name)
            or (collision == "capture" and "replica-aside" in leaf)
        ):
            injected = True
            target.write_bytes(b"racing replica")
        return original(filesystem, source, parent, leaf, **kwargs)

    with monkeypatch.context() as injection:
        injection.setattr(filesystem_type, "rename", race)
        result = _publish(root, writer)
    assert injected and result.status == "diverged"
    assert any(
        path.read_bytes() == b"racing replica" for path in target.parent.iterdir() if path.is_file()
    )
    assert schema.META_REPLICA_DIVERGENCE in _metadata(writer)


@pytest.mark.skipif(
    os.name != "posix", reason="native displacement race uses the Linux rename seam"
)
@pytest.mark.parametrize("preservation_blocked", [False, True])
def test_rehashes_displaced_name_after_sync_replaces_prechecked_inode(
    store, monkeypatch, preservation_blocked
):
    root, writer = store
    assert _publish(root, writer).status == "published"
    target = replica.replica_path(root)
    _commit(writer)
    backend = held_fs._backend()
    original = backend._rename_noreplace
    replaced = False

    def race(source, destination, **kwargs):
        nonlocal replaced
        if preservation_blocked and destination.startswith(".foreign-"):
            raise PermissionError("foreign relocation is temporarily blocked")
        if source == target.name and not replaced:
            replaced = True
            competitor = target.with_name("incoming")
            competitor.write_bytes(b"displaced foreign inode")
            competitor.replace(target)
        return original(source, destination, **kwargs)

    with monkeypatch.context() as injection:
        injection.setattr(backend, "_rename_noreplace", race)
        result = _publish(root, writer)
    assert replaced and result.status == "diverged"
    if preservation_blocked:
        pending = json.loads(_metadata(writer)[schema.META_PENDING_REPLICA_PUBLICATION])
        marker = json.loads(_metadata(writer)[schema.META_REPLICA_DIVERGENCE])
        retained = root / marker["source_leaf"]
        assert retained.parent.name == pending["workspace_leaf"]
        assert retained.read_bytes() == b"displaced foreign inode"
        assert "preservation pending" in result.reason
    else:
        assert any(
            path.read_bytes() == b"displaced foreign inode"
            for path in target.parent.iterdir()
            if path.is_file()
        )


@pytest.mark.parametrize("failure", ["cancel", "authority", "lease", "sharing"])
def test_interruption_after_intent_remains_retryable(store, monkeypatch, failure):
    root, writer = store
    target = replica.replica_path(root)
    filesystem_type = _filesystem_type(root)
    original = filesystem_type.rename
    interrupted = False

    def stop(filesystem, source, parent, leaf, **kwargs):
        nonlocal interrupted
        if leaf == target.name:
            interrupted = True
            if failure == "sharing":
                return held_fs.HeldResult(
                    error=held_fs.HeldFsError("IO_REFUSED", "sharing violation")
                )
        return original(filesystem, source, parent, leaf, **kwargs)

    def allowed():
        return not (interrupted and failure == "authority")

    with monkeypatch.context() as injection:
        injection.setattr(filesystem_type, "rename", stop)
        if failure == "lease":
            injection.setattr(writer, "_lease_check", lambda: not interrupted)
        result = replica.publish_replica(
            root,
            writer,
            authority_check=allowed,
            deadline=time.monotonic() + 10,
            cancelled=lambda: interrupted and failure == "cancel",
        )
    assert interrupted and result.status == "retry_pending"
    assert schema.META_PENDING_REPLICA_PUBLICATION in _metadata(writer)
    assert schema.META_REPLICA_DIVERGENCE not in _metadata(writer)
    assert _publish(root, writer).status == "published"


def test_every_name_that_a_publication_makes_is_in_the_change_log_before_the_file_is(store, monkeypatch):
    """Catches a private file that a walk crossed by a publication does not list, because the publication ended between
    the new name and its registration."""
    root, writer = store
    filesystem_type = _filesystem_type(root)
    rename, parent = filesystem_type.rename, filesystem_type.parent
    folder, made = replica.replica_path(root).parent, []

    def logged(name):
        return any((replica._DESCRIPTOR, name) in scope.changes.names
                   for scope in reserved_paths._ACTIVE_IDENTITY_COORDINATION.get() if scope.changes is not None)

    def renamed(filesystem, source, into, leaf, **how):
        place = next(path for path in (folder, *folder.glob(".*")) if path.is_dir() and path.stat().st_ino == into.identity.inode)
        made.append((leaf, logged((place / leaf).relative_to(root).as_posix())))
        return rename(filesystem, source, into, leaf, **how)

    def opened(filesystem, relative, *arguments, **how):
        if how.get("create") and not (root / relative).exists():
            made.append((Path(relative).name, logged(relative)))
        return parent(filesystem, relative, *arguments, **how)

    monkeypatch.setattr(filesystem_type, "rename", renamed)
    monkeypatch.setattr(filesystem_type, "parent", opened)
    target = replica.replica_path(root)
    assert _publish(root, writer).status == "published"
    _commit(writer)
    assert _publish(root, writer).status == "published"
    _commit(writer)
    target.write_bytes(b"foreign replica")
    assert _publish(root, writer).status == "diverged"
    names = [name for name, _logged in made]
    assert names[0] == folder.name and names.count(target.name) == 2
    assert any("replica-aside" in name for name in names) and any(name.startswith(".foreign-") for name in names)
    assert [name for name, was_logged in made if not was_logged] == []


@pytest.mark.parametrize("made", [True, False], ids=["fails after its effect", "is refused"])
@pytest.mark.parametrize("foreign", [True, False], ids=["a file set aside", "the replica"])
def test_a_name_that_a_publication_does_not_record_ends_the_list_of_private_files(store, monkeypatch, foreign, made):
    """Catches a list that counts as proved and lacks a private file, because the publication failed between the new
    name and its record. Also catches a walk of the vault for each refused try."""
    root, writer = store
    target = replica.replica_path(root)
    if foreign:
        assert _publish(root, writer).status == "published"
        _commit(writer)
        target.write_bytes(b"foreign replica")
    filesystem_type = _filesystem_type(root)
    rename, drop = filesystem_type.rename, reserved_paths.invalidate_identity_catalogue
    failed, ended = [], []

    def failing(filesystem, source, into, leaf, **how):
        if not (leaf.startswith(".foreign-") if foreign else leaf == target.name):
            return rename(filesystem, source, into, leaf, **how)
        if made:
            rename(filesystem, source, into, leaf, **how).require()
        failed.append(leaf)
        return held_fs.HeldResult(error=held_fs.HeldFsError("IO_REFUSED", "the disk went away"))

    monkeypatch.setattr(filesystem_type, "rename", failing)
    monkeypatch.setattr(reserved_paths, "invalidate_identity_catalogue", lambda vault: (ended.append(vault), drop(vault)))
    assert _publish(root, writer).status != "published"
    assert len(failed) == 1
    assert (target.parent / failed[0]).exists() == made
    assert bool(ended) == made


def _clock(injection):
    """Move the monotonic clock forward; the snapshot and the publisher both read it."""
    monotonic, offset = time.monotonic, [0.0]
    injection.setattr(time, "monotonic", lambda: monotonic() + offset[0])

    def advance(seconds):
        offset[0] += seconds

    return advance


def _on_copied_integrity_check(injection, effect):
    """Run ``effect`` as the copied store's integrity check starts.

    Returns the statements SQLite interrupted: a stop inside the check, not at the
    phase boundary after it, is what keeps a long validation bounded.
    """
    connect = sqlite3.connect
    interrupted = []

    class CopiedStore(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if sql == "PRAGMA integrity_check":
                effect()
            try:
                return super().execute(sql, *args, **kwargs)
            except sqlite3.OperationalError:
                interrupted.append(sql)
                raise

    def copied(database, *args, **kwargs):
        if Path(database).name.startswith(snapshot._PREFIX):
            kwargs["factory"] = CopiedStore
        return connect(database, *args, **kwargs)

    injection.setattr(sqlite3, "connect", copied)
    return interrupted


def test_lost_custody_stops_the_copy_inside_its_integrity_check(store, monkeypatch):
    # The custody recheck is paced by time, not by SQL work; it must still stop a long check.
    root, writer = store
    for _ in range(40):  # history the integrity check takes several progress-handler steps over
        _commit(writer)
    custody = [True]
    with monkeypatch.context() as injection:
        advance = _clock(injection)

        def lose_custody():
            custody[0] = False
            advance(snapshot._RECHECK_SECONDS)

        interrupted = _on_copied_integrity_check(injection, lose_custody)
        result = replica.publish_replica(
            root, writer, authority_check=lambda: custody[0], deadline=time.monotonic() + 10
        )
    assert interrupted == ["PRAGMA integrity_check"]
    assert result.status == "retry_pending" and result.reason == "publication authority was lost"
    assert not replica.replica_path(root).exists()
    assert _publish(root, writer).status == "published"


def test_changed_fencing_token_stops_the_copy_inside_its_integrity_check(store, monkeypatch):
    # A fenced writer's lease check raises its own error; SQLite must not swallow it as corruption.
    root, writer = store
    for _ in range(40):  # history the integrity check takes several progress-handler steps over
        _commit(writer)
    fenced = [False]

    def lease_check():
        if fenced[0]:
            raise OpError("WRITER_FENCED", "writer lease fencing token 1 is no longer current")
        return True

    with monkeypatch.context() as injection:
        injection.setattr(writer, "_lease_check", lease_check)
        advance = _clock(injection)

        def fence():
            fenced[0] = True
            advance(snapshot._RECHECK_SECONDS)

        interrupted = _on_copied_integrity_check(injection, fence)
        with pytest.raises(OpError, match="WRITER_FENCED"):
            _publish(root, writer)
    assert interrupted == ["PRAGMA integrity_check"]
    assert not replica.replica_path(root).exists()
    assert _publish(root, writer).status == "published"


def test_deadline_inside_the_copied_integrity_check_is_a_retryable_timeout(store, monkeypatch):
    # Running out of time says nothing about the copy: never COLLECTION_SNAPSHOT_INVALID.
    root, writer = store
    for _ in range(40):  # history the integrity check takes several progress-handler steps over
        _commit(writer)
    with monkeypatch.context() as injection:
        advance = _clock(injection)
        interrupted = _on_copied_integrity_check(injection, lambda: advance(60))
        result = _publish(root, writer)
    assert interrupted == ["PRAGMA integrity_check"]
    assert result.status == "retry_pending"
    assert result.reason.startswith("COLLECTION_SNAPSHOT_DEADLINE")
    assert schema.META_PENDING_REPLICA_PUBLICATION in _metadata(writer)
    assert _publish(root, writer).status == "published"


def test_recovery_reports_old_head_and_flush_reaches_later_committed_head(store, monkeypatch):
    root, writer = store
    filesystem_type = _filesystem_type(root)
    original = filesystem_type.flush_directory

    def stop_after_install(filesystem, parent):
        if replica.replica_path(root).exists():
            return held_fs.HeldResult(error=held_fs.HeldFsError("IO_REFUSED", "sharing violation"))
        return original(filesystem, parent)

    with monkeypatch.context() as injection:
        injection.setattr(filesystem_type, "flush_directory", stop_after_install)
        assert _publish(root, writer).status == "retry_pending"
    expected = _commit(writer)
    result = _recover(root, writer)
    assert result.status == "published" and (result.commit_seq, result.head_hash) == (0, None)
    result = _publish(root, writer)
    assert result.status == "published" and (result.commit_seq, result.head_hash) == expected


def test_replica_tree_and_standalone_snapshot_share_owner_without_generic_access(store):
    root, writer = store
    standalone = ".exomem-collection-snapshot-" + "a" * 32 + ".sqlite"
    for path, descriptor in (
        ("_COLLECTIONS/" + standalone, "collection-replica"),
        ("Records/" + standalone, "collection-snapshot"),
    ):
        assert reserved_paths.classify_logical(path).descriptor_id == descriptor
        with reserved_paths._subsystem_authority_scope("collection_store.replica"):
            assert reserved_paths.owner_authorized(descriptor)
    assert _publish(root, writer).status == "published"
    with pytest.raises(reserved_paths.ReservedPathLeafError):
        reserved_paths.read_generic_bytes(root, str(replica.replica_path(root).relative_to(root)))


def test_hard_process_crash_resumes_verified_stage_after_displacement(store):
    root, writer = store
    assert _publish(root, writer).status == "published"
    expected = _commit(writer)
    target = replica.replica_path(root)
    writer.close()
    script = """
import os, sys, time
from pathlib import Path
from evermatter import held_fs
from evermatter.collection_store import connection, replica
root = Path(sys.argv[1])
with held_fs.acquire(root).require() as fs:
    filesystem_type = type(fs)
original = filesystem_type.rename
def crash(fs, source, parent, leaf, **kwargs):
    result = original(fs, source, parent, leaf, **kwargs)
    if 'replica-aside' in leaf:
        os._exit(73)
    return result
filesystem_type.rename = crash
with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as writer:
    replica.publish_replica(root, writer, authority_check=lambda: True, deadline=time.monotonic()+10)
"""
    child = subprocess.run(
        [sys.executable, "-c", script, str(root)], capture_output=True, timeout=15
    )
    assert child.returncode == 73, child.stderr.decode()
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as reopened:
        pending = json.loads(_metadata(reopened)[schema.META_PENDING_REPLICA_PUBLICATION])
        workspace = target.parent / pending["workspace_leaf"]
        assert not target.exists() and (workspace / pending["stage_leaf"]).exists()
        result = _recover(root, reopened)
        assert result.status == "published" and (result.commit_seq, result.head_hash) == expected
        assert not list(target.parent.glob(".exomem-collection-*"))
        with closing(connection.open_reader(target)) as reader:
            assert reader.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def test_changed_epoch_leaves_durable_intent_retryable(store, monkeypatch):
    root, writer = store
    filesystem_type = _filesystem_type(root)
    original = filesystem_type.rename

    def sharing(filesystem, source, parent, leaf, **kwargs):
        if leaf == connection.STORE_FILENAME:
            return held_fs.HeldResult(error=held_fs.HeldFsError("IO_REFUSED", "sharing violation"))
        return original(filesystem, source, parent, leaf, **kwargs)

    with monkeypatch.context() as injection:
        injection.setattr(filesystem_type, "rename", sharing)
        assert _publish(root, writer).status == "retry_pending"
    pending = _metadata(writer)[schema.META_PENDING_REPLICA_PUBLICATION]
    with writer.transaction() as conn:
        conn.execute("INSERT INTO store_meta VALUES (?,?)", (schema.META_LEASE_EPOCH, "new-epoch"))
    result = _recover(root, writer)
    assert result.status == "retry_pending"
    assert _metadata(writer)[schema.META_PENDING_REPLICA_PUBLICATION] == pending
    assert schema.META_REPLICA_DIVERGENCE not in _metadata(writer)


@pytest.mark.parametrize("invalid", ["stage", "head"])
def test_invalid_intent_cannot_delete_unowned_content_or_publish_nonancestor(store, invalid):
    root, writer = store
    victim = root / "owner.md"
    victim.write_bytes(b"owner content")
    metadata = _metadata(writer)
    pending = {
        "version": 2,
        "phase": "ready",
        "token": "a" * 32,
        "workspace_leaf": ".exomem-collection-replica-work-" + "a" * 32,
        "workspace_identity": {"device": 1, "inode": 1, "kind": "directory", "link_count": 2},
        "stage_leaf": "../owner.md"
        if invalid == "stage"
        else ".exomem-collection-snapshot-" + "a" * 32 + ".sqlite",
        "sha256": hashlib.sha256(victim.read_bytes()).hexdigest(),
        "store_id": metadata[schema.META_STORE_ID],
        "instance_id": metadata[schema.META_INSTANCE_ID],
        "commit_seq": 1 if invalid == "head" else 0,
        "head_hash": "c" * 64 if invalid == "head" else None,
        "lease_epoch": None,
    }
    with writer.transaction() as conn:
        conn.execute(
            "INSERT INTO store_meta VALUES (?,?)",
            (schema.META_PENDING_REPLICA_PUBLICATION, json.dumps(pending)),
        )
    assert _recover(root, writer).status == "diverged"
    assert victim.read_bytes() == b"owner content"
    assert not replica.replica_path(root).exists()


@pytest.mark.parametrize("failure", ["authority", "lease", "sharing"])
def test_foreign_preservation_failure_keeps_bytes_and_durable_divergence(
    store, monkeypatch, failure
):
    root, writer = store
    assert _publish(root, writer).status == "published"
    target = replica.replica_path(root)
    target.write_bytes(b"foreign requiring preservation")

    def diverged():
        return schema.META_REPLICA_DIVERGENCE in _metadata(writer)

    filesystem_type = _filesystem_type(root)
    original = filesystem_type.rename

    def sharing(filesystem, source, parent, leaf, **kwargs):
        if leaf.startswith(".foreign-"):
            return held_fs.HeldResult(error=held_fs.HeldFsError("IO_REFUSED", "sharing violation"))
        return original(filesystem, source, parent, leaf, **kwargs)

    with monkeypatch.context() as injection:
        if failure == "lease":
            injection.setattr(writer, "_lease_check", lambda: not diverged())
        if failure == "sharing":
            injection.setattr(filesystem_type, "rename", sharing)
        result = replica.publish_replica(
            root,
            writer,
            authority_check=lambda: not (failure == "authority" and diverged()),
            deadline=time.monotonic() + 10,
        )
    assert result.status == "diverged" and "preservation pending" in result.reason
    assert target.read_bytes() == b"foreign requiring preservation"
    assert diverged()
    assert _publish(root, writer).status == "diverged"


def test_callback_refusal_and_wrong_vault_binding_have_no_publication_effect(store, tmp_path):
    root, writer = store
    before = _metadata(writer)
    result = replica.publish_replica(
        root, writer, authority_check=lambda: False, deadline=time.monotonic() + 10
    )
    assert result.status == "retry_pending" and _metadata(writer) == before
    assert not replica.replica_path(root).parent.exists()
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(connection.CollectionStoreError, match="COLLECTION_STORE_VAULT_MISMATCH"):
        _publish(other, writer)
    assert not replica.replica_path(other).parent.exists()


def test_a_store_that_another_program_holds_is_published_later(store):
    root, writer = store
    path = connection.store_path(root)
    writer.connection.execute("PRAGMA busy_timeout=0")
    with closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        assert _publish(root, writer).status == "retry_pending"
        other.execute("ROLLBACK")
    assert _publish(root, writer).status == "published"


def test_missing_knowledge_base_is_retryable_without_bootstrapping(store):
    root, writer = store
    (root / kb_dirname()).rename(root / "saved-kb")
    metadata = _metadata(writer)
    assert _publish(root, writer).status == "retry_pending"
    assert _metadata(writer) == metadata
    assert not (root / kb_dirname()).exists()


def test_failed_foreign_stage_relocation_cannot_delete_changed_bytes_on_context_exit(
    store, monkeypatch
):
    # Defensive guard for out-of-model private mutation, not shared sync input.
    root, writer = store
    original = snapshot.staged_collection_snapshot
    changed = None

    @contextmanager
    def mutate_after_validation(*args, **kwargs):
        nonlocal changed
        with original(*args, **kwargs) as artifact:
            changed = artifact.path
            changed.write_bytes(b"foreign content in the original stage inode")
            yield artifact

    monkeypatch.setattr(snapshot, "staged_collection_snapshot", mutate_after_validation)
    result = replica.publish_replica(
        root,
        writer,
        authority_check=lambda: schema.META_REPLICA_DIVERGENCE not in _metadata(writer),
        deadline=time.monotonic() + 10,
    )
    assert result.status == "diverged" and "preservation pending" in result.reason
    assert changed.read_bytes() == b"foreign content in the original stage inode"


@pytest.mark.skipif(os.name != "posix", reason="shared-name unlink race uses POSIX descriptors")
def test_retirement_never_unlinks_a_shared_name_that_sync_can_replace(store, monkeypatch):
    root, writer = store
    assert _publish(root, writer).status == "published"
    _commit(writer)
    target = replica.replica_path(root)
    backend = held_fs._backend()
    original = backend._unlink
    shared_inode = target.parent.stat().st_ino
    foreign = b"sync input arriving between ownership check and unlink"
    shared_unlinks = []

    def arriving(name, **kwargs):
        if os.fstat(kwargs["dir_fd"]).st_ino == shared_inode and str(name).startswith(
            (".exomem-collection-snapshot-", ".exomem-collection-replica-aside-")
        ):
            shared_unlinks.append(name)
            incoming = target.with_name("incoming")
            incoming.write_bytes(foreign)
            incoming.replace(target.with_name(name))
        return original(name, **kwargs)

    monkeypatch.setattr(backend, "_unlink", arriving)
    monkeypatch.setattr(os, "supports_dir_fd", os.supports_dir_fd | {arriving})
    result = _publish(root, writer)
    assert result.status == "published", result
    assert not shared_unlinks, "sync-replaceable names must never be destructively retired"


@pytest.mark.parametrize("pending", [False, True])
def test_matching_replacement_requires_actual_file_flush_before_success(
    store, monkeypatch, pending
):
    root, writer = store
    original = replica._Publisher.bookkeeping

    def before_promotion(publisher, values):
        if schema.META_PUBLISHED_REPLICA_HEAD in values:
            raise SystemExit("installed but not promoted")
        return original(publisher, values)

    with monkeypatch.context() as injection:
        if pending:
            injection.setattr(replica._Publisher, "bookkeeping", before_promotion)
            with pytest.raises(SystemExit):
                _publish(root, writer)
        else:
            assert _publish(root, writer).status == "published"
    target = replica.replica_path(root)
    incoming = target.with_name("incoming")
    incoming.write_bytes(target.read_bytes())
    incoming.replace(target)
    inode = target.stat().st_ino
    before = _metadata(writer)
    original_fsync = os.fsync
    attempted = False

    def fail_actual_file(descriptor):
        nonlocal attempted
        if os.fstat(descriptor).st_ino == inode:
            attempted = True
            raise OSError("installed replacement file flush failed")
        return original_fsync(descriptor)

    with monkeypatch.context() as injection:
        injection.setattr(os, "fsync", fail_actual_file)
        result = _recover(root, writer) if pending else _publish(root, writer)
    assert result.status == "retry_pending" and attempted
    assert _metadata(writer) == before
    assert (_recover(root, writer) if pending else _publish(root, writer)).status == "published"


def test_a_filesystem_whose_renames_do_not_flush_gets_each_rename_flushed_before_the_next_name_change(
    store, monkeypatch
):
    """Defect: the swap skips a directory flush on a filesystem whose rename and directory unlink
    do not flush their parents, as on Windows. A crash can then keep a later unlink of the
    displaced replica but lose the rename that installed its successor: no copy survives."""
    root, writer = store
    assert _publish(root, writer).status == "published"
    _commit(writer)  # the next publication displaces this replica, then installs its own
    filesystem_type = _filesystem_type(root)
    monkeypatch.setattr(filesystem_type, "name_changes_flush_parents", False)
    replica_directory = replica.replica_path(root).parent
    unflushed, probing, ordered = set(), [False], []

    def which(directory):
        for path in (replica_directory, *replica_directory.glob(".exomem-collection-replica-work-*")):
            if os.stat(path).st_ino == directory.identity.inode:
                return "replica" if path == replica_directory else "workspace"
        return None

    def changes(original, marks):
        def changed(filesystem, *args, **kwargs):
            if not probing[0]:  # a capability probe's own scratch names are not the publication's
                ordered.append((original.__name__, set(unflushed)))
            result = original(filesystem, *args, **kwargs)
            if result.ok and not probing[0]:
                marks()
            return result
        return changed

    def renamed():
        unflushed.update({"replica", "workspace"})

    def removed():
        unflushed.discard("workspace")
        unflushed.add("replica")

    backend = held_fs._backend()
    flush, bookkeeping, probe = filesystem_type.flush_directory, replica._Publisher.bookkeeping, backend.probe

    def flushed(filesystem, directory):
        result = flush(filesystem, directory)
        if result.ok:
            unflushed.discard(which(directory))
        return result

    def recorded(publisher, values):
        if schema.META_PUBLISHED_REPLICA_HEAD in values:
            ordered.append(("promotion", set(unflushed)))
        return bookkeeping(publisher, values)

    def probed(path):
        probing[0] = True
        try:
            return probe(path)
        finally:
            probing[0] = False

    monkeypatch.setattr(filesystem_type, "rename", changes(filesystem_type.rename, renamed))
    monkeypatch.setattr(filesystem_type, "unlink", changes(filesystem_type.unlink, lambda: None))
    monkeypatch.setattr(filesystem_type, "unlink_directory", changes(filesystem_type.unlink_directory, removed))
    monkeypatch.setattr(filesystem_type, "flush_directory", flushed)
    monkeypatch.setattr(replica._Publisher, "bookkeeping", recorded)
    monkeypatch.setattr(backend, "probe", probed)
    assert _publish(root, writer).status == "published"
    assert [name for name, _ in ordered].count("rename") == 2
    assert [(name, waiting) for name, waiting in ordered if waiting] == []


def _crash_staging(root, boundary):
    diagnostic_prefix = "staging-boundary "
    script = """
import os, sqlite3, sys, time
started = time.monotonic()
def note(phase):
    print(sys.argv[3] + phase + ' ' + str(time.monotonic() - started), file=sys.stderr, flush=True)
note('entry')
from pathlib import Path
from contextlib import contextmanager
from evermatter import held_fs
from evermatter.collection_store import connection, replica, snapshot
note('imports-returned')
root, boundary = Path(sys.argv[1]), sys.argv[2]
note('filesystem-enter')
with held_fs.acquire(root).require() as fs:
    filesystem_type = type(fs)
note('filesystem-returned')
original_parent = filesystem_type.parent
def parent(fs, relative, **kwargs):
    allocating = kwargs.get('exclusive') and kwargs.get('create')
    if allocating and boundary == 'intent':
        os._exit(73)
    result = original_parent(fs, relative, **kwargs)
    if allocating and boundary == 'allocation':
        os._exit(73)
    return result
filesystem_type.parent = parent
original_snapshot = snapshot.staged_collection_snapshot
@contextmanager
def staged(*args, **kwargs):
    note('snapshot-enter')
    # Old publication has no operation directory; still die before backup.
    if boundary not in {'ready', 'legacy-journal', 'substitution'}:
        os._exit(73)
    with original_snapshot(*args, **kwargs) as artifact:
        note('snapshot-ready')
        if boundary == 'legacy-journal':
            conn = sqlite3.connect(artifact.path, isolation_level=None)
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('DELETE FROM store_meta')
            assert artifact.path.with_name(artifact.path.name + '-journal').is_file()
            os._exit(73)
        if boundary == 'ready':
            os._exit(73)
        yield artifact
snapshot.staged_collection_snapshot = staged
if boundary == 'substitution':
    validate = snapshot._validate
    def replace_stage(conn, *args, **kwargs):
        result = validate(conn, *args, **kwargs)
        path = Path(conn.execute('PRAGMA database_list').fetchone()[2])
        path.replace(root / 'retained-stage.sqlite')
        path.write_bytes(b'foreign stage')
        return result
    snapshot._validate = replace_stage
note('writer-enter')
with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as writer:
    note('writer-returned')
    note('replica-enter')
    result = replica.publish_replica(root, writer, authority_check=lambda: True, deadline=time.monotonic()+10)
    if boundary == 'substitution':
        assert result.status == 'retry_pending' and 'stage identity changed' in result.reason, result
        os._exit(73)
"""
    try:
        child = subprocess.run(
            [sys.executable, "-c", script, str(root), boundary, diagnostic_prefix],
            capture_output=True, timeout=15,
        )
    except subprocess.TimeoutExpired as error:
        output = error.stderr or b""
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        # The prefix fixes this test's boundary protocol; unrelated stderr stays out of this report.
        notes = [line for line in output.splitlines() if line.startswith(diagnostic_prefix)]
        raise AssertionError(f"staging child exceeded its 15-second bound; boundaries={notes}") from error
    assert child.returncode == 73, child.stderr.decode()


@pytest.mark.parametrize("boundary", ["intent", "allocation", "identity", "ready"])
def test_hard_death_before_ready_retires_the_intent_and_its_proven_stage(store, boundary):
    root, writer = store
    writer.close()
    _crash_staging(root, boundary)
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as reopened:
        pending = json.loads(_metadata(reopened)[schema.META_PENDING_REPLICA_PUBLICATION])
        assert pending["phase"] == "staging" and "sha256" not in pending
        assert "head_hash" not in pending and "commit_seq" not in pending
        workspace = replica.replica_path(root).parent / pending["workspace_leaf"]
        assert workspace.exists() == (boundary != "intent")
        assert (pending["workspace_identity"] is None) == (boundary in {"intent", "allocation"})
        if boundary == "identity":
            assert not list(workspace.iterdir())
        if boundary == "ready":
            assert (workspace / pending["stage_leaf"]).is_file()
        result = _recover(root, reopened)
        # Admission completes on this outcome: it carries no reason and leaves no intent.
        assert result.status == "retry_pending" and result.reason is None
        assert schema.META_PENDING_REPLICA_PUBLICATION not in _metadata(reopened)
        # A new process proves the stage by the intent token that its content copied.
        assert not workspace.exists()
        assert _publish(root, reopened).status == "published"


@pytest.mark.parametrize("recovery", ["restart", "adopt-local"])
def test_a_store_copy_at_the_stage_name_that_is_not_the_intents_stage_stays(store, recovery):
    root, writer = store
    assert _publish(root, writer).status == "published"
    target = replica.replica_path(root)
    _commit(writer)
    writer.close()
    _crash_staging(root, "ready")
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as reopened:
        raw = _metadata(reopened)[schema.META_PENDING_REPLICA_PUBLICATION]
        pending = json.loads(raw)
        stage = target.parent / pending["workspace_leaf"] / pending["stage_leaf"]
        # The published replica is the same store and instance, but an earlier intent made it.
        stage.write_bytes(target.read_bytes())
        if recovery == "restart":
            assert _recover(root, reopened).status == "published"
        else:
            result = replica.discard_abandoned_publication(
                root, reopened, raw, predecessor=hashlib.sha256(target.read_bytes()).hexdigest(),
                authority_check=lambda: True, deadline=time.monotonic() + 10,
            )
            assert "workspace was kept" in result
        assert stage.read_bytes() == target.read_bytes()


def test_adopt_local_removes_an_abandoned_stage_that_its_content_proves(store):
    root, writer = store
    writer.close()
    _crash_staging(root, "ready")
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as reopened:
        raw = _metadata(reopened)[schema.META_PENDING_REPLICA_PUBLICATION]
        workspace = replica.replica_path(root).parent / json.loads(raw)["workspace_leaf"]
        assert workspace.is_dir()
        assert replica.discard_abandoned_publication(
            root, reopened, raw, predecessor=None, authority_check=lambda: True, deadline=time.monotonic() + 10,
        ) is None
        assert not workspace.exists()


@pytest.mark.parametrize("unexpected", ["unrecorded", "identity"])
def test_recovery_leaves_an_unproved_directory_and_its_contents_untouched(store, unexpected):
    root, writer = store
    writer.close()
    _crash_staging(root, "allocation" if unexpected == "unrecorded" else "ready")
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as reopened:
        raw = _metadata(reopened)[schema.META_PENDING_REPLICA_PUBLICATION]
        pending = json.loads(raw)
        workspace = replica.replica_path(root).parent / pending["workspace_leaf"]
        if unexpected == "identity":
            workspace.rename(workspace.with_name("original-workspace"))
            workspace.mkdir()
        victim = workspace / "owner-input"
        victim.write_bytes(b"unknown content")
        assert _publish(root, reopened).status == "published"
        assert victim.read_bytes() == b"unknown content"
        assert schema.META_PENDING_REPLICA_PUBLICATION not in _metadata(reopened)


@pytest.mark.parametrize("boundary", ["ready", "legacy-journal"])
def test_staging_rollback_keeps_the_published_predecessor_and_only_an_unproved_stage(store, caplog, boundary):
    root, writer = store
    assert _publish(root, writer).status == "published"
    target = replica.replica_path(root)
    predecessor = target.read_bytes()
    expected = _commit(writer)
    writer.close()
    _crash_staging(root, boundary)

    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as reopened:
        metadata = _metadata(reopened)
        pending = json.loads(metadata[schema.META_PENDING_REPLICA_PUBLICATION])
        workspace = target.parent / pending["workspace_leaf"]
        original_workspace = {path.name: path.read_bytes() for path in workspace.iterdir()}
        journal = pending["stage_leaf"] + "-journal"
        assert (journal in original_workspace) == (boundary == "legacy-journal")

        restored = _recover(root, reopened)
        assert restored.status == "published" and (restored.commit_seq, restored.head_hash) == (0, None)
        assert target.read_bytes() == predecessor
        metadata = _metadata(reopened)
        assert schema.META_PENDING_REPLICA_PUBLICATION not in metadata
        result = _publish(root, reopened)
        assert result.status == "published" and (result.commit_seq, result.head_hash) == expected
        notices = [record.message for record in caplog.records if record.name == replica.__name__]
        if boundary == "ready":
            # The stage's content proves it, so recovery removes it with its workspace.
            assert not workspace.exists() and notices == []
        else:
            # An older version's rollback journal leaves the stage unproved.
            assert {path.name: path.read_bytes() for path in workspace.iterdir()} == original_workspace
            assert len(notices) == 1 and str(workspace) not in notices[0]


@pytest.mark.skipif(os.name != "posix", reason="Windows pins the stage against substitution during SQLite validation")
def test_cold_staging_recovery_and_adopt_local_leave_a_substituted_file_untouched(store):
    root, writer = store
    assert _publish(root, writer).status == "published"
    target = replica.replica_path(root)
    predecessor = target.read_bytes()
    _commit(writer)
    writer.close()
    _crash_staging(root, "substitution")

    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as reopened:
        raw = _metadata(reopened)[schema.META_PENDING_REPLICA_PUBLICATION]
        pending = json.loads(raw)
        stage = target.parent / pending["workspace_leaf"] / pending["stage_leaf"]
        assert _recover(root, reopened).status == "published"
        assert schema.META_PENDING_REPLICA_PUBLICATION not in _metadata(reopened)
        assert stage.read_bytes() == b"foreign stage"
        assert target.read_bytes() == predecessor

        # Adopt-local uses the same workspace rule for an abandoned staging intent.
        result = replica.discard_abandoned_publication(
            root, reopened, raw, predecessor=hashlib.sha256(predecessor).hexdigest(),
            authority_check=lambda: True, deadline=time.monotonic() + 10,
        )
        assert "workspace was kept" in result
        assert stage.read_bytes() == b"foreign stage"


def test_staging_recovery_proves_the_predecessor_before_retiring_the_intent(store):
    root, writer = store
    assert _publish(root, writer).status == "published"
    target = replica.replica_path(root)
    foreign = target.read_bytes() + b"\0"
    _commit(writer)
    writer.close()
    _crash_staging(root, "ready")
    target.write_bytes(foreign)
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as reopened:
        raw = _metadata(reopened)[schema.META_PENDING_REPLICA_PUBLICATION]
        pending = json.loads(raw)
        stage = target.parent / pending["workspace_leaf"] / pending["stage_leaf"]
        assert _recover(root, reopened).status == "diverged"
        assert _metadata(reopened)[schema.META_PENDING_REPLICA_PUBLICATION] == raw
        assert stage.is_file()
        assert [path.read_bytes() for path in target.parent.glob(".foreign-*")] == [foreign]


def _complete_ready_in_another_process(root, *, advance=False):
    script = """
import hashlib, json, sys, time
from pathlib import Path
from evermatter.collection_store import connection, replica
sys.path.insert(0, sys.argv[3])
from test_collection_store_replica import _commit
root = Path(sys.argv[1])
with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as writer:
    result = replica.recover_replica(root, writer, authority_check=lambda: True,
                                    deadline=time.monotonic()+10)
    assert result.status in {'published', 'retry_pending'}, result
    if sys.argv[2] == 'advance':
        assert result.status == 'published', result
        _commit(writer)
        result = replica.publish_replica(root, writer, authority_check=lambda: True,
                                        deadline=time.monotonic()+10)
        assert result.status == 'published', result
    print(json.dumps({'metadata': dict(writer.connection.execute('SELECT key,value FROM store_meta')),
                      'sha256': hashlib.sha256(replica.replica_path(root).read_bytes()).hexdigest()}))
"""
    child = subprocess.run(
        [sys.executable, "-c", script, str(root), "advance" if advance else "finish",
         str(Path(__file__).resolve().parent)],
        capture_output=True, text=True, timeout=15,
    )
    assert child.returncode == 0, child.stderr
    return json.loads(child.stdout)


@pytest.mark.skipif(os.name != "posix", reason="Windows defers displaced-file deletion while A retains its handle")
def test_a_resumed_publisher_preserves_an_independent_processes_newer_head(store, monkeypatch):
    root, writer = store
    assert _publish(root, writer).status == "published"
    _commit(writer)

    def interrupted(_publisher, _pending, **_kwargs):
        raise SystemExit("ready copy awaiting another process")

    with monkeypatch.context() as injection:
        injection.setattr(replica._Publisher, "resolve", interrupted)
        with pytest.raises(SystemExit):
            _publish(root, writer)
    writer.close()
    completed = None
    original = snapshot._file_sha256

    def complete_while_verifying(descriptor, check=None):
        nonlocal completed
        if completed is None:
            completed = _complete_ready_in_another_process(root, advance=True)
        return original(descriptor, check)

    @contextmanager
    def step(_patience, _cancelled):
        with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as current:
            yield current, lambda: True

    monkeypatch.setattr(snapshot, "_file_sha256", complete_while_verifying)
    result = replica.publish_replica_concurrently(root, step=step, deadline=time.monotonic() + 20)
    assert result.status == "retry_pending" and completed is not None
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as current:
        assert _metadata(current) == completed["metadata"]
    assert hashlib.sha256(replica.replica_path(root).read_bytes()).hexdigest() == completed["sha256"]


def test_cancellation_closes_snapshot_owners_without_deleting_an_independently_installed_inode(
    store, monkeypatch
):
    root, writer = store
    assert _publish(root, writer).status == "published"
    _commit(writer)
    writer.close()
    completed = None
    original = snapshot._file_sha256

    def install_while_verifying_predecessor(descriptor, check=None):
        nonlocal completed
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            metadata = dict(reader.execute("SELECT key,value FROM store_meta"))
        raw = metadata.get(schema.META_PENDING_REPLICA_PUBLICATION)
        pending = json.loads(raw) if raw else None
        if completed is None and pending is not None and pending["phase"] == "ready":
            aside = (replica.replica_path(root).parent / pending["workspace_leaf"]
                     / f".exomem-collection-replica-aside-{pending['token']}")
            if aside.exists() and aside.stat().st_ino == os.fstat(descriptor).st_ino:
                completed = _complete_ready_in_another_process(root)
                assert completed["sha256"] == pending["sha256"]
        return original(descriptor, check)

    @contextmanager
    def step(_patience, _cancelled):
        with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as current:
            yield current, lambda: True

    monkeypatch.setattr(snapshot, "_file_sha256", install_while_verifying_predecessor)
    result = replica.publish_replica_concurrently(
        root, step=step, deadline=time.monotonic() + 20, cancelled=lambda: completed is not None
    )
    assert completed is not None and result.status == "retry_pending"
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as current:
        assert _metadata(current) == completed["metadata"]
        # Windows may defer workspace removal until this publisher closes its readers.
        assert _recover(root, current).status == "published"
    target = replica.replica_path(root)
    assert hashlib.sha256(target.read_bytes()).hexdigest() == completed["sha256"]
    assert not list(target.parent.glob(".exomem-collection-replica-work-*"))


def test_replacement_after_outside_fsync_requires_flushing_the_replacement(store, monkeypatch):
    root, writer = store
    assert _publish(root, writer).status == "published"
    target = replica.replica_path(root)
    original_inode = target.stat().st_ino
    replacement_inode = None
    flushed = set()
    fsync = os.fsync

    def replace_after_fsync(descriptor):
        nonlocal replacement_inode
        inode = os.fstat(descriptor).st_ino
        result = fsync(descriptor)
        flushed.add(inode)
        if inode == original_inode and replacement_inode is None:
            incoming = target.with_name("incoming")
            incoming.write_bytes(target.read_bytes())
            incoming.replace(target)
            replacement_inode = target.stat().st_ino
        return result

    @contextmanager
    def step(_patience, _cancelled):
        yield writer, lambda: True

    monkeypatch.setattr(os, "fsync", replace_after_fsync)
    before = _metadata(writer)
    result = replica.publish_replica_concurrently(root, step=step, deadline=time.monotonic() + 10)
    assert result.status == "retry_pending" and replacement_inode is not None
    assert _metadata(writer) == before and replacement_inode not in flushed
    assert replica.publish_replica_concurrently(
        root, step=step, deadline=time.monotonic() + 10
    ).status == "published"
    assert replacement_inode in flushed


@pytest.mark.skipif(os.name != "posix", reason="ancestor ABA uses POSIX directory rename semantics")
def test_cold_recovery_reads_the_verified_database_when_its_ancestor_is_temporarily_replaced(
    store, tmp_path, monkeypatch
):
    root, writer = store
    raw_a, raw_b = '{"request_id":"copy-a"}', '{"request_id":"copy-b"}'
    with writer.transaction() as conn:
        conn.execute("INSERT INTO store_meta VALUES (?,?)", (authority.PENDING_CREATE, raw_a))
    bookkeeping = replica._Publisher.bookkeeping

    def before_promotion(publisher, values):
        if schema.META_PUBLISHED_REPLICA_HEAD in values:
            raise SystemExit("installed ready copy awaiting recovery")
        return bookkeeping(publisher, values)

    with monkeypatch.context() as injection:
        injection.setattr(replica._Publisher, "bookkeeping", before_promotion)
        with pytest.raises(SystemExit):
            _publish(root, writer)
    target = replica.replica_path(root)
    expected_sha = hashlib.sha256(target.read_bytes()).hexdigest()
    alternate, retained = tmp_path / "alternate", tmp_path / "retained"
    shutil.copytree(target.parent, alternate)
    with closing(sqlite3.connect(alternate / target.name)) as conn:
        conn.execute("UPDATE store_meta SET value=? WHERE key=?", (raw_b, authority.PENDING_CREATE))
        conn.commit()
    with closing(connection.open_reader(target)) as original_reader:
        original_metadata = dict(original_reader.execute("SELECT key,value FROM store_meta"))
    with closing(connection.open_reader(alternate / target.name)) as alternate_reader:
        alternate_metadata = dict(alternate_reader.execute("SELECT key,value FROM store_meta"))
    for key in (schema.META_STORE_ID, schema.META_INSTANCE_ID, schema.META_COMMIT_SEQ,
                schema.META_STORE_HEAD_HASH, schema.META_LEASE_EPOCH):
        assert original_metadata.get(key) == alternate_metadata.get(key)
    assert original_metadata[authority.PENDING_CREATE] != alternate_metadata[authority.PENDING_CREATE]
    open_read_only = connection._open_read_only
    swapped = False

    def swap_ancestor_at_sqlite_open(path, busy_timeout_ms):
        nonlocal swapped
        if swapped:
            return open_read_only(path, busy_timeout_ms)
        swapped = True
        target.parent.rename(retained)
        alternate.rename(target.parent)
        try:
            return open_read_only(path, busy_timeout_ms)
        finally:
            target.parent.rename(alternate)
            retained.rename(target.parent)

    monkeypatch.setattr(connection, "_open_read_only", swap_ancestor_at_sqlite_open)
    result = _recover(root, writer)
    assert result.status == "published" and swapped
    metadata = _metadata(writer)
    assert metadata[schema.META_PUBLISHED_INTENT_SHA256] == hashlib.sha256(raw_a.encode()).hexdigest()
    assert metadata[schema.META_LAST_PUBLISHED_REPLICA_SHA256] == expected_sha
    assert hashlib.sha256(target.read_bytes()).hexdigest() == expected_sha


def test_abandoned_predecessor_aside_releases_owners_before_workspace_removal(store, monkeypatch):
    root, writer = store
    assert _publish(root, writer).status == "published"
    predecessor = _metadata(writer)[schema.META_LAST_PUBLISHED_REPLICA_SHA256]
    _commit(writer)
    filesystem_type = _filesystem_type(root)
    rename = filesystem_type.rename

    def interrupted(filesystem, source, parent, leaf, **kwargs):
        result = rename(filesystem, source, parent, leaf, **kwargs)
        if "replica-aside" in leaf:
            raise SystemExit("predecessor captured before adoption")
        return result

    with monkeypatch.context() as injection:
        injection.setattr(filesystem_type, "rename", interrupted)
        with pytest.raises(SystemExit):
            _publish(root, writer)
    raw = _metadata(writer)[schema.META_PENDING_REPLICA_PUBLICATION]
    pending = json.loads(raw)
    workspace = replica.replica_path(root).parent / pending["workspace_leaf"]
    assert (workspace / f".exomem-collection-replica-aside-{pending['token']}").is_file()
    # Adopt-local drops this intent before retiring its predecessor and owned stage.
    with writer.transaction() as conn:
        conn.execute("DELETE FROM store_meta WHERE key=?", (schema.META_PENDING_REPLICA_PUBLICATION,))
    result = replica.discard_abandoned_publication(
        root, writer, raw, predecessor=predecessor, authority_check=lambda: True,
        deadline=time.monotonic() + 10,
    )
    assert result is None and not workspace.exists()


def test_adopt_local_preserves_a_replaced_replica_workspace(store, monkeypatch):
    root, writer = store

    @contextmanager
    def interrupt_stage(*_args, **_kwargs):
        raise SystemExit("workspace recorded before the stage")
        yield

    with monkeypatch.context() as injection:
        injection.setattr(snapshot, "staged_collection_snapshot", interrupt_stage)
        with pytest.raises(SystemExit):
            _publish(root, writer)
    raw = _metadata(writer)[schema.META_PENDING_REPLICA_PUBLICATION]
    pending = json.loads(raw)
    workspace = replica.replica_path(root).parent / pending["workspace_leaf"]
    workspace.rename(workspace.with_name("retained-workspace"))
    workspace.mkdir()
    replacement = workspace / pending["stage_leaf"]
    replacement.write_bytes(b"foreign file with the same name")
    with writer.transaction() as conn:
        conn.execute("DELETE FROM store_meta WHERE key=?", (schema.META_PENDING_REPLICA_PUBLICATION,))

    result = replica.discard_abandoned_publication(
        root, writer, raw, predecessor=None, authority_check=lambda: True,
        deadline=time.monotonic() + 10,
    )

    assert "different identity" in result
    assert replacement.read_bytes() == b"foreign file with the same name"


def test_adopt_local_keeps_a_copied_workspace_with_verified_stage_and_predecessor(store, monkeypatch):
    root, writer = store
    _, pending = _killed_at(root, writer, monkeypatch, "replica-aside", after=True)
    raw = _metadata(writer)[schema.META_PENDING_REPLICA_PUBLICATION]
    predecessor = _metadata(writer)[schema.META_LAST_PUBLISHED_REPLICA_SHA256]
    workspace = replica.replica_path(root).parent / pending["workspace_leaf"]
    original = workspace.rename(workspace.with_name("original-workspace"))
    shutil.copytree(original, workspace)
    assert workspace.stat().st_ino != original.stat().st_ino
    files = {path.name: path.read_bytes() for path in workspace.iterdir()}
    assert {hashlib.sha256(data).hexdigest() for data in files.values()} == {pending["sha256"], predecessor}
    with writer.transaction() as conn:
        conn.execute("DELETE FROM store_meta WHERE key=?", (schema.META_PENDING_REPLICA_PUBLICATION,))

    result = replica.discard_abandoned_publication(
        root, writer, raw, predecessor=predecessor, authority_check=lambda: True, deadline=time.monotonic() + 10,
    )

    assert "files match the recorded digests" in result
    assert {path.name: path.read_bytes() for path in workspace.iterdir()} == files
