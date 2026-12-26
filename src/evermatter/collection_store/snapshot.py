"""Context-managed staging for consistent collection-store snapshots."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing, contextmanager, nullcontext, suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from .. import held_fs, reserved_paths
from ..cli_ops import OpError
from . import authority, connection, legacy_originals, reader_gate, schema, tokens

_PREFIX = ".exomem-collection-snapshot-"
_TOKEN = re.compile(r"[0-9a-f]{32}", re.ASCII)
_BUSY_TIMEOUT_MS = 50
_COMPANIONS = ("-wal", "-shm", "-journal")
# How often the copy, validation and hash loops rerun the caller's custody and fencing
# check. Its cost would otherwise grow with the store. The deadline is compared on every
# step, and every phase boundary runs the full check.
_RECHECK_SECONDS = 0.1


def _file_sha256(descriptor: int, check: Callable[[], None] | None = None) -> str:
    os.lseek(descriptor, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    while chunk := os.read(descriptor, 1024 * 1024):
        if check is not None:
            check()
        digest.update(chunk)
    return digest.hexdigest()


def _uuid(value: str) -> None:
    if str(uuid.UUID(value)) != value:
        raise ValueError("noncanonical UUID")


def _head(commit_seq: int, head: str | None) -> None:
    if type(commit_seq) is not int or commit_seq < 0:
        raise ValueError("invalid commit sequence")
    if commit_seq == 0:
        if head is not None:
            raise ValueError("genesis has a head")
    else:
        tokens._hex64(head, "store head")


def validated_lineage(metadata, check: Callable[[], None] = lambda: None):
    """Read the maintained lineage wire without scanning stored payloads."""
    sequence = int(metadata[schema.META_COMMIT_SEQ])
    lineage = json.loads(metadata[schema.META_LINEAGE])
    if not isinstance(lineage, list) or not lineage:
        raise ValueError("invalid lineage")
    current_found = False
    for entry in lineage:
        check()
        _uuid(entry["instance_id"])
        if entry["adopted_from"] is not None:
            _uuid(entry["adopted_from"])
        _head(entry["adopted_at_commit_seq"], entry["head_hash"])
        if entry["adopted_at_commit_seq"] > sequence:
            raise ValueError("lineage is ahead of the store")
        current_found |= entry["instance_id"] == metadata[schema.META_INSTANCE_ID]
    if not current_found:
        raise ValueError("current instance is absent from lineage")
    return lineage


def _validate(conn: sqlite3.Connection, raw_check: Callable[[], None], *,
              version: int | None = None) -> dict[str, str]:
    """The copy's ``store_meta``, once its bytes, head and lineage check out at ``version``.

    ``version`` is the current schema unless ``migrate_copy`` checks an earlier copy first.
    """
    from .native_operands import FileRole, register_native_operands

    # An error from the caller's own check (custody, fencing, a transient read) is re-raised
    # as itself: only the copy's own validation may call the copy invalid.
    stopped: list[BaseException] = []

    def check() -> None:
        try:
            raw_check()
        except BaseException as error:
            stopped.append(error)
            raise

    try:
        check()
        # Standalone copies bind persisted index operands to their own metadata file.
        register_native_operands(conn, databases={FileRole.STORE: "main"})
        if conn.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise ValueError("standalone journaling unavailable")
        check()
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("integrity check failed")
        check()
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("foreign key check failed")
        check()
        metadata = legacy_originals.metadata(conn)
        if schema.schema_version(conn) != (schema.SCHEMA_VERSION if version is None else version):
            raise ValueError("unsupported schema")
        _uuid(metadata[schema.META_STORE_ID])
        _uuid(metadata[schema.META_INSTANCE_ID])
        sequence_text = metadata[schema.META_COMMIT_SEQ]
        sequence = int(sequence_text)
        if str(sequence) != sequence_text:
            raise ValueError("invalid commit sequence")
        head = metadata.get(schema.META_STORE_HEAD_HASH)
        _head(sequence, head)
        tail = conn.execute(
            "SELECT commit_seq,store_head_hash,event_hash FROM txns ORDER BY commit_seq DESC LIMIT 1"
        ).fetchone()
        if sequence == 0:
            if tail is not None:
                raise ValueError("genesis has transactions")
        else:
            if tail is None or tail[:2] != (sequence, head):
                raise ValueError("metadata disagrees with transaction tail")
            tokens._hex64(tail[2], "transaction event hash")
        validated_lineage(metadata, check)
        return metadata
    except (KeyError, TypeError, ValueError, AttributeError, sqlite3.DatabaseError) as error:
        if stopped and error is stopped[-1]:
            raise
        raise connection.CollectionStoreError(
            "COLLECTION_SNAPSHOT_INVALID", "copied store failed snapshot validation"
        ) from error


def migrate_copy(path: Path, check: Callable[[], None] = lambda: None) -> None:
    """Bring a private copy of a store that an earlier release wrote to the current schema.

    The copy first passes ``_validate`` at its own schema, so a damaged copy refuses as
    invalid before anything migrates it. A copy at the current schema stays as it is, and the
    caller's own validation refuses a newer or unreadable one as before. The migration takes
    no writer lease and rewrites the file in place, so only a private copy may pass here.
    """
    stopped = []

    def checked():
        try:
            check()
        except BaseException as error:
            stopped.append(error)
            raise

    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        try:
            with connection.checked_sql(conn, checked):
                found = schema.schema_version(conn, ceiling=schema.SCHEMA_VERSION)
                if not 0 < found < schema.SCHEMA_VERSION:
                    return
                _validate(conn, checked, version=found)
        except (sqlite3.DatabaseError, schema.SchemaMetadataError, schema.SchemaVersionError) as error:
            if stopped and error is stopped[-1]:
                raise
            return
    try:
        with connection.staging_store(path, check=checked):
            pass  # The staging writer migrates the copy in one transaction.
    except Exception as error:  # noqa: BLE001 - a copy that cannot migrate is as unusable as a damaged one
        if stopped and error is stopped[-1]:
            raise
        raise connection.CollectionStoreError(
            "COLLECTION_SNAPSHOT_INVALID", "copied store failed its schema migration"
        ) from error


def _backup_fill(source_path: Path, *, preserve_schema: bool):
    """The whole-file copy: SQLite's online backup of the store, as backup and Cloud portability need it."""

    def fill(destination: sqlite3.Connection, check: Callable[[], None], paced_check: Callable[[], None]) -> None:
        source = (connection._open_read_only(source_path, _BUSY_TIMEOUT_MS)[0]
                  if preserve_schema else connection.open_reader(source_path, busy_timeout_ms=_BUSY_TIMEOUT_MS))
        with closing(source):
            check()
            source.execute("BEGIN")
            source.execute("SELECT key FROM store_meta LIMIT 1").fetchone()
            check()
            source.backup(destination, pages=64, sleep=0.01, progress=lambda _status, _remaining, _total: paced_check())

    return fill


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


#: The holder label of a collection copy's read snapshot (``connection.pinned_read``). While one is open,
#: the store thread's WAL bound skips its truncating attempt, which cannot finish past that snapshot.
COPY_HOLDER = "collection store copy"


def _collection_fill(source_path: Path):
    """The collection copy: every table of the live store except what store mode adds to it.

    The copy is made in one read transaction over the attached live store. Each table the live store
    holds is created and, unless it is one of ``schema.VAULT_STORE_TABLES``, filled with every row. The
    lexical and graph objects that a migration copied in (named by ``store_mode_objects``) are left out
    whole. The AUTOINCREMENT counters of the copied tables carry over. Indexes and triggers follow the
    rows, so no trigger fires on the copy.
    """

    def fill(destination: sqlite3.Connection, check: Callable[[], None], paced_check: Callable[[], None]) -> None:
        from .native_operands import FileRole, register_native_operands

        # An expression index reads its operands' metadata from the copy's own tables, so it binds to "main".
        register_native_operands(destination, databases={FileRole.STORE: "main"})
        destination.execute("ATTACH DATABASE ? AS live", (f"{Path(source_path).resolve().as_uri()}?mode=ro",))
        with (reader_gate.gate_for(source_path).collection_copy(check),
              connection.pinned_read(source_path, COPY_HOLDER), connection.checked_sql(destination, paced_check)):
            destination.execute("BEGIN")
            # The first read pins one snapshot of the live store for everything below.
            found = int(destination.execute(
                "SELECT value FROM live.store_meta WHERE key = ?", (schema.META_SCHEMA_VERSION,)).fetchone()[0])
            if found != schema.SCHEMA_VERSION:
                raise connection.CollectionStoreError(
                    "COLLECTION_STORE_SCHEMA_PENDING" if found < schema.SCHEMA_VERSION else "COLLECTION_STORE_SCHEMA_NEWER",
                    "the collection store is not at the schema that this release copies")
            # A store older than the schema that adds store mode has no objects to leave out.
            left_out = {name for (name,) in destination.execute("SELECT name FROM live.store_mode_objects")
                        } if found >= schema.VAULT_STORE_SCHEMA_VERSION else set()
            # SQLite's own schema kinds (table, index, trigger, view) decide the order, so no list of them is kept.
            by_kind: dict[str, dict[str, str]] = {}
            for kind, name, owner, sql in destination.execute(
                    "SELECT type, name, tbl_name, sql FROM live.sqlite_master "
                    "WHERE sql IS NOT NULL AND substr(name, 1, 7) <> 'sqlite_'").fetchall():
                if name not in left_out and owner not in left_out:
                    by_kind.setdefault(kind, {})[name] = sql
            tables, indexes = by_kind.pop("table", {}), by_kind.pop("index", {})
            # A virtual table's shadow tables and module state are not rows to copy, so refuse the copy.
            if any(name in tables for (name,) in destination.execute(
                    "SELECT name FROM pragma_table_list WHERE schema = 'live' AND type = 'virtual'")):
                raise connection.CollectionStoreError(
                    "COLLECTION_SNAPSHOT_INVALID", "the collection store holds a virtual table that store mode does not own")
            for sql in tables.values():
                destination.execute(sql)
            check()
            # The schema fixes this set: store mode's tables stay in the copy, empty.
            copied = [name for name in tables
                      if name not in (*schema.VAULT_STORE_TABLES, *schema.DERIVED_INDEX_TABLES)]
            for name in copied:
                columns = destination.execute(
                    "SELECT name, type, pk FROM pragma_table_xinfo(?, 'live') WHERE hidden = 0 ORDER BY cid", (name,)).fetchall()
                names = [_quoted(column) for column, _type, _pk in columns]
                without_rowid = destination.execute(
                    "SELECT wr FROM pragma_table_list WHERE schema = 'live' AND name = ?", (name,)).fetchone()[0]
                keyed = [column for column in columns if column[2]]
                # A rowid table keeps its rowids, which an INTEGER PRIMARY KEY column already carries.
                if not without_rowid and not (len(keyed) == 1 and keyed[0][1].upper() == "INTEGER"):
                    names.insert(0, "rowid")
                listed = ", ".join(names)
                if name == "store_meta":
                    from ..save_settle import OUTCOME, RESULT

                    # Save proofs belong to the live vault store, including earlier results with page details.
                    destination.execute(
                        f"INSERT INTO main.{_quoted(name)}({listed}) SELECT {listed} FROM live.{_quoted(name)} "
                        "WHERE key NOT GLOB ? AND key NOT GLOB ?", (OUTCOME + "*", RESULT + "*"),
                    )
                else:
                    destination.execute(f"INSERT INTO main.{_quoted(name)}({listed}) SELECT {listed} FROM live.{_quoted(name)}")
                check()
            # A copied index's state rows would read as built on the restored store; the
            # declarations copy as warming so the restored store's backfill builds them.
            if "item_reference_state" in copied:
                destination.execute("UPDATE item_reference_state SET built_through=0, ready=0")
            if "item_date_state" in copied:
                destination.execute("UPDATE item_date_state SET built_through=0, ready=0")
            # An AUTOINCREMENT counter outlives the rows it numbered (a dropped rollup keeps its id), so a copy that
            # derived it from its rows would reissue an id. The counters of the tables left empty stay out with them.
            destination.execute("DELETE FROM main.sqlite_sequence")
            destination.execute(
                f"INSERT INTO main.sqlite_sequence(name, seq) SELECT name, seq FROM live.sqlite_sequence "
                f"WHERE name IN ({', '.join('?' * len(copied))})", copied)
            for sql in indexes.values():
                destination.execute(sql)
            for sqls in by_kind.values():
                for sql in sqls.values():
                    destination.execute(sql)
            destination.execute(f"PRAGMA main.user_version = {int(destination.execute('PRAGMA live.user_version').fetchone()[0])}")
            destination.execute("COMMIT")
        # Integrity checks cover every attached database, and the copy alone must stand.
        destination.execute("DETACH DATABASE live")

    return fill


@dataclass(frozen=True, slots=True)
class SnapshotArtifact:
    path: Path
    size_bytes: int
    file_sha256: str
    schema_version: int
    store_id: str
    instance_id: str
    commit_seq: int
    head_hash: str | None
    lineage_json: str
    lease_epoch: str | None
    pending_create_raw: str | None
    file_identity: held_fs.StableIdentity | None = None


def _unlink_proven_stage(filesystem, parent, leaf, identity, version, recheck) -> bool:
    """Unlink ``leaf`` only while it names the proven file, unchanged since ``version``; return whether it did."""
    result = filesystem.file(parent, leaf, access="mutate")
    if result.error is not None:
        return False
    with result.require() as named:
        if named.identity != identity or identity.link_count != 1:
            return False
        for suffix in _COMPANIONS:
            companion = filesystem.file(parent, leaf + suffix, access="identity")
            if companion.ok:
                companion.require().close()
                return False
            if companion.error.code != "MISSING":
                return False
        recheck()
        if named.version() != version:
            return False
        filesystem.unlink(named).require()
    return True


class _LeaseLost(Exception):
    """The caller's lease check refused a stage retirement."""


class _HeldStage:
    """A stage allocation that this process could not retire yet.

    The open duplicate descriptor keeps the file's identity from naming a new allocation, so a
    later step in this process still proves the stage by identity and version.
    """

    def __init__(self, leaf, file, version):
        self.leaf, self.identity, self.version = leaf, file.identity, version
        self.pin = os.dup(file.descriptor)

    def close(self):
        if self.pin is not None:
            os.close(self.pin)
            self.pin = None


# One slot per vault: a vault has at most one staging intent, and a newer stage replaces an older pin.
_HELD_STAGES: dict[str, _HeldStage] = {}
_HELD_STAGES_GUARD = threading.Lock()


def _hold_stage(vault_root, stage) -> None:
    with _HELD_STAGES_GUARD:
        previous = _HELD_STAGES.get(key := reserved_paths._vault_identity_key(vault_root))
        _HELD_STAGES[key] = stage
    if previous is not None:
        previous.close()


def retire_held_stage(vault_root, filesystem, parent, leaf, recheck) -> bool:
    """Unlink a stage that this process allocated and still holds open; return whether it did.

    The caller holds the name-change gate and records the removal. A failed proof or filesystem
    error drops the hold, so the stage stays for its owner and never stalls recovery. Any other
    exception from ``recheck`` keeps the hold for the next attempt.
    """
    key = reserved_paths._vault_identity_key(vault_root)
    with _HELD_STAGES_GUARD:
        stage = _HELD_STAGES.get(key)
    if stage is None:
        return False
    try:
        retired = stage.leaf == leaf and _unlink_proven_stage(
            filesystem, parent, leaf, stage.identity, stage.version, recheck
        )
    except (held_fs.HeldFsError, OSError):
        retired = False
    with _HELD_STAGES_GUARD:
        if _HELD_STAGES.get(key) is stage:
            del _HELD_STAGES[key]
    stage.close()
    return retired


@contextmanager
def staged_snapshot(
    vault_root: Path,
    *,
    directory: Path,
    deadline: float,
    cancelled: Callable[[], bool] | None = None,
    scratch_token: str | None = None,
    cleanup: bool = True,
) -> Iterator[SnapshotArtifact]:
    """Stage the live vault store, requiring its current schema as before."""
    with staged_store_snapshot(
        connection.store_path(vault_root), directory=directory, deadline=deadline,
        cancelled=cancelled, scratch_token=scratch_token, cleanup=cleanup,
    ) as artifact:
        yield artifact


@contextmanager
def staged_store_snapshot(
    source_path: Path,
    *,
    directory: Path,
    deadline: float,
    cancelled: Callable[[], bool] | None = None,
    scratch_token: str | None = None,
    preserve_schema: bool = False,
    cleanup: bool = True,
) -> Iterator[SnapshotArtifact]:
    """Yield a closed, fsynced whole-file copy of the store in the caller's existing private directory."""
    with _staged_copy(
        _backup_fill(source_path, preserve_schema=preserve_schema), directory=directory, deadline=deadline,
        cancelled=cancelled, scratch_token=scratch_token, preserve_schema=preserve_schema, cleanup=cleanup,
    ) as artifact:
        yield artifact


@contextmanager
def staged_collection_snapshot(
    vault_root: Path,
    *,
    directory: Path,
    deadline: float,
    cancelled: Callable[[], bool] | None = None,
    scratch_token: str | None = None,
    cleanup: bool = True,
    workspace_identity: held_fs.StableIdentity | None = None,
    claimed: Callable[[], bool] | None = None,
    lease: Callable[[], None] | None = None,
) -> Iterator[SnapshotArtifact]:
    """Stage the live vault store as the collection replica: its collection data without store mode's tables.

    The copy has the live store's schema, so it adopts as a store of that schema. It carries every
    collection row and none of the pages, lexical rows or graph rows that a store-mode vault keeps.
    In file mode those tables are empty, so the copy holds the same data as ``staged_snapshot``.
    """
    with _staged_copy(
        _collection_fill(connection.store_path(vault_root)), directory=directory, deadline=deadline,
        cancelled=cancelled, scratch_token=scratch_token, cleanup=cleanup, attaches_source=True,
        vault_root=vault_root, workspace_identity=workspace_identity, claimed=claimed, lease=lease,
    ) as artifact:
        yield artifact


class DeadlineElapsed(TimeoutError):
    """A staged copy passed its deadline (``COLLECTION_SNAPSHOT_DEADLINE``); a later copy can still finish."""


@contextmanager
def _staged_copy(
    fill: Callable[[sqlite3.Connection, Callable[[], None], Callable[[], None]], None],
    *,
    directory: Path,
    deadline: float,
    cancelled: Callable[[], bool] | None = None,
    scratch_token: str | None = None,
    preserve_schema: bool = False,
    cleanup: bool = True,
    attaches_source: bool = False,
    vault_root: Path | None = None,
    workspace_identity: held_fs.StableIdentity | None = None,
    claimed: Callable[[], bool] | None = None,
    lease: Callable[[], None] | None = None,
) -> Iterator[SnapshotArtifact]:
    """Yield a closed, fsynced copy in the caller's existing private directory.

    ``fill(destination, check, paced_check)`` writes the scratch database; this stages, validates and
    fsyncs whatever it wrote. This trusted internal API authorizes only its unique scratch family. The
    caller owns staging-directory access and any later destination publication.
    ``deadline`` is an absolute monotonic cooperative limit; OS I/O can block.
    ``cancelled`` (the caller's custody and fencing check) may raise its own error.
    It runs at every phase boundary, and at most every ``_RECHECK_SECONDS`` within a
    phase. A passed deadline raises ``DeadlineElapsed``, a ``TimeoutError`` (COLLECTION_SNAPSHOT_DEADLINE),
    never COLLECTION_SNAPSHOT_INVALID.
    ``fill`` opens and closes whatever it reads the live store through: a reader for the backup, an attached
    database for the collection copy. This function owns only the scratch database's connection.
    ``attaches_source`` opens the scratch database as a URI, so that the fill can attach the source read-only.
    Publication supplies the identity of its exclusive workspace and passes ``cleanup=False``.
    ``claimed`` returns True once publication has durably recorded the stage's digest. Until then,
    this context retires its still-held allocation when it exits. After the claim, publication
    recovery owns retirement. ``lease`` asks the coordinator just before that unlink and raises once
    the lease is lost; the stage then stays for the next owner's recovery.
    """
    checked_at = 0.0

    def check() -> None:
        nonlocal checked_at
        if time.monotonic() >= deadline:
            raise DeadlineElapsed("COLLECTION_SNAPSHOT_DEADLINE: snapshot staging deadline elapsed")
        if cancelled is not None and cancelled():
            raise connection.CollectionStoreError(
                "COLLECTION_SNAPSHOT_CANCELLED", "snapshot staging was cancelled"
            )
        checked_at = time.monotonic()

    def paced_check() -> None:
        now = time.monotonic()
        if now >= deadline:
            raise DeadlineElapsed("COLLECTION_SNAPSHOT_DEADLINE: snapshot staging deadline elapsed")
        if now - checked_at >= _RECHECK_SECONDS:
            check()

    check()
    if scratch_token is not None and (
        not isinstance(scratch_token, str) or not _TOKEN.fullmatch(scratch_token)
    ):
        raise ValueError("invalid snapshot scratch token")
    directory = Path(directory) if workspace_identity is not None else Path(directory).resolve(strict=True)
    path = directory / f"{_PREFIX}{scratch_token or secrets.token_hex(16)}.sqlite"
    descriptor_id = reserved_paths.REPLICA_DESCRIPTOR_ID
    route = None
    if workspace_identity is not None:
        assert vault_root is not None
        with reserved_paths._subsystem_authority_scope("collection_store.replica"):
            route = reserved_paths._owner_relative_path(vault_root, path, descriptor_id, operation="replica stage")
        path = route.target
    root = route.trust_root if route is not None else directory
    parent_relative = route.held_relative.parent.as_posix() if route is not None else "."
    owned_file = None
    owns_companions = False
    cleanup_digest = None
    artifact = None
    validated = settled = None
    with held_fs.acquire(root).require() as filesystem:
        with filesystem.parent(parent_relative).require() as parent:
            if workspace_identity is not None and not held_fs._same_file_identity(parent.identity, workspace_identity):
                raise held_fs.HeldFsError("IDENTITY_CHANGED", "publication workspace identity changed")

            def require_workspace() -> None:
                # Reopen the named vault with its already-probed capabilities, without writing a probe there.
                with held_fs._backend().acquire(root, capability=filesystem.capabilities).require() as named:
                    if not held_fs._same_file_identity(named.root_identity, filesystem.root_identity):
                        raise held_fs.HeldFsError("IDENTITY_CHANGED", "publication vault identity changed")
                    reserved_paths._require_owner_parent(named, route, parent)

            def require_stage() -> None:
                require_workspace()
                with filesystem.file(parent, path.name, access="identity").require() as named:
                    if named.identity != identity or identity.link_count != 1:
                        raise held_fs.HeldFsError("IDENTITY_CHANGED", "publication stage identity changed")

            def stage_version():
                verified = settled if settled is not None else validated
                # Before validation, the open allocation's current version is the only witness.
                return verified if verified is not None else owned_file.version()

            def custody() -> None:
                require_workspace()
                if lease is None:
                    return
                try:
                    lease()
                except AssertionError:
                    raise
                except Exception as error:  # noqa: BLE001 - the caller's check names its own refusal types
                    raise _LeaseLost from error

            def retire_partial_stage(version) -> None:
                nonlocal owned_file
                # The open allocation proves custody only in this process. A failed
                # proof leaves the stage to its owner. The caller handles a busy gate.
                with (
                    reserved_paths._subsystem_authority_scope("collection_store.replica"),
                    reserved_paths._identity_coordination_scope(
                        root, descriptor_ids=(descriptor_id,), deadline=time.monotonic(),
                    ),
                ):
                    require_workspace()
                    if not _unlink_proven_stage(filesystem, parent, path.name, identity, version, custody):
                        return
                    # Windows finishes deletion when the last handle closes.
                    owned_file.close()
                    owned_file = None
                    reserved_paths._publish_owner_identity_delta(
                        root, descriptor_id, put={}, remove={route.logical_relative.as_posix(): identity},
                    )

            try:
                check()
                coordination = (nullcontext() if route is None else reserved_paths._owner_name_change(
                    root, descriptor_id, partial(reserved_paths._name_holds, filesystem, parent, path.name, None),
                    deadline=deadline,
                ))
                with reserved_paths._subsystem_authority_scope("collection_store.replica"), coordination:
                    if route is not None:
                        require_workspace()
                    # Keep the original allocation open across SQLite's separate writer.
                    owned_file = filesystem.file(
                        parent, path.name, create=True, exclusive=True
                    ).require()
                    identity = owned_file.identity
                    if route is not None:
                        reserved_paths._publish_owner_identity_delta(
                            root, descriptor_id, put={route.logical_relative.as_posix(): identity}, remove={},
                        )
                for suffix in _COMPANIONS:
                    existing = filesystem.file(parent, path.name + suffix)
                    if existing.ok:
                        existing.require().close()
                        raise connection.CollectionStoreError(
                            "COLLECTION_SNAPSHOT_INVALID", "snapshot scratch family already exists"
                        )
                    if existing.error.code != "MISSING":
                        raise existing.error
                owns_companions = route is None
                check()
                validated_digest = None
                with ExitStack() as sql:
                    if route is not None:
                        if os.name == "nt":
                            from .. import _held_fs_windows, mutation_lock

                            # Deny leaf replacement during the pathname-based open and copy.
                            pin = mutation_lock._windows_open_path(
                                path, directory=False,
                                access=_held_fs_windows.FILE_READ_DATA | _held_fs_windows.FILE_READ_ATTRIBUTES,
                                share=_held_fs_windows.FILE_SHARE_READ | _held_fs_windows.FILE_SHARE_WRITE,
                            )
                            sql.callback(mutation_lock._windows_close_handle, pin)
                            if _held_fs_windows._identity(pin) != identity:
                                raise held_fs.HeldFsError("IDENTITY_CHANGED", "publication stage identity changed")
                        require_stage()
                    target = path.as_uri() if attaches_source else path
                    if route is not None:
                        target = f"{target}?mode=rw"
                    with closing(sqlite3.connect(
                        target, uri=attaches_source, isolation_level=None, timeout=_BUSY_TIMEOUT_MS / 1000,
                    )) as destination:
                        check()
                        if route is not None:
                            require_stage()
                            # Rollback stays in memory so allocation introduces only one private name.
                            if destination.execute("PRAGMA main.journal_mode=MEMORY").fetchone() != ("memory",):
                                raise connection.CollectionStoreError(
                                    "COLLECTION_SNAPSHOT_INVALID", "replica staging requires a companion-free copy",
                                )
                        fill(destination, check, paced_check)
                        check()
                        if route is not None:
                            # Restore the portable on-disk mode before sampling the bytes to validate.
                            if destination.execute("PRAGMA main.journal_mode=DELETE").fetchone() != ("delete",):
                                raise connection.CollectionStoreError(
                                    "COLLECTION_SNAPSHOT_INVALID", "standalone journaling unavailable",
                                )
                            validated = owned_file.version()
                            if validated.size == 0:
                                raise held_fs.HeldFsError("IDENTITY_CHANGED", "replica stage is empty")
                        with connection.checked_sql(destination, paced_check):
                            version = schema.schema_version(destination) if preserve_schema else None
                            metadata = _validate(destination, check, version=version)
                        if validated is not None:
                            require_stage()
                            validated_digest = _file_sha256(owned_file.descriptor, paced_check)
                            if owned_file.version() != validated:
                                raise held_fs.HeldFsError("IDENTITY_CHANGED", "replica stage changed during validation")
                check()
                if route is not None:
                    require_stage()
                if any(path.with_name(path.name + suffix).exists() for suffix in _COMPANIONS):
                    raise connection.CollectionStoreError(
                        "COLLECTION_SNAPSHOT_INVALID", "snapshot requires SQLite companions"
                    )
                owns_companions = False
                with filesystem.file(parent, path.name, access="write").require() as file:
                    if file.identity != identity:
                        raise connection.CollectionStoreError(
                            "COLLECTION_SNAPSHOT_INVALID", "snapshot file identity changed"
                        )
                    descriptor = file.descriptor
                    settled = file.version() if validated is not None else None
                    if settled is None:
                        digest = _file_sha256(descriptor, paced_check)
                    else:
                        assert validated_digest is not None
                        digest = validated_digest
                        # The SQLite writer can update timestamps when it closes on Windows.
                        if settled != validated and _file_sha256(descriptor, paced_check) != digest:
                            raise held_fs.HeldFsError("IDENTITY_CHANGED", "validated replica stage changed")
                    size = os.fstat(descriptor).st_size
                    check()
                    os.fsync(descriptor)
                check()
                if route is not None:
                    require_stage()
                    if owned_file.version() != settled:
                        raise held_fs.HeldFsError("IDENTITY_CHANGED", "validated replica stage changed")
                cleanup_digest = digest
                artifact = SnapshotArtifact(
                    path=path,
                    file_identity=identity if route is not None else None,
                    size_bytes=size,
                    file_sha256=digest,
                    schema_version=int(metadata[schema.META_SCHEMA_VERSION]),
                    store_id=metadata[schema.META_STORE_ID],
                    instance_id=metadata[schema.META_INSTANCE_ID],
                    commit_seq=int(metadata[schema.META_COMMIT_SEQ]),
                    head_hash=metadata.get(schema.META_STORE_HEAD_HASH),
                    lineage_json=metadata[schema.META_LINEAGE],
                    lease_epoch=metadata.get(schema.META_LEASE_EPOCH),
                    pending_create_raw=metadata.get(authority.PENDING_CREATE),
                )
                yield artifact
            finally:
                try:
                    if owned_file is not None and route is not None:
                        if artifact is None or claimed is None or not claimed():
                            version = None
                            try:
                                version = stage_version()
                                retire_partial_stage(version)
                            except OpError as error:
                                if error.code == "MUTATION_BUSY" and owned_file is not None and version is not None:
                                    # Keep the allocation open so this process can retire it once the gate frees.
                                    with suppress(OSError):
                                        _hold_stage(vault_root, _HeldStage(path.name, owned_file, version))
                            except (held_fs.HeldFsError, OSError):
                                pass
                            except _LeaseLost:
                                pass  # the stage stays for the next owner's recovery; the original outcome stands
                    elif owned_file is not None and cleanup:
                        for suffix in ("", *(_COMPANIONS if owns_companions else ())):
                            current = filesystem.file(parent, path.name + suffix, access="mutate")
                            if current.error is not None and current.error.code == "MISSING":
                                continue
                            if cleanup_digest is not None and current.error is not None:
                                continue
                            with current.require() as file:
                                if suffix == "" and not held_fs._same_file_identity(
                                    file.identity, identity
                                ):
                                    continue
                                if suffix == "" and cleanup_digest is not None:
                                    # Publication can fail while the original
                                    # inode now contains foreign input. Retain it.
                                    try:
                                        if _file_sha256(file.descriptor) != cleanup_digest:
                                            continue
                                    except OSError:
                                        continue
                                filesystem.unlink(file).require()
                finally:
                    if owned_file is not None:
                        owned_file.close()
