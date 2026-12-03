"""Context-managed staging for consistent collection-store snapshots."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, closing, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from .. import held_fs, reserved_paths, state_paths
from . import authority, connection, legacy_originals, schema, tokens

_PREFIX = ".exomem-collection-snapshot-"
_TOKEN = re.compile(r"[0-9a-f]{32}", re.ASCII)
_BUSY_TIMEOUT_MS = 50
_COMPANIONS = ("-wal", "-shm", "-journal")
# How often the copy, validation and hash loops rerun the caller's custody and fencing
# check. Its cost would otherwise grow with the store. The deadline is compared on every
# step, and every phase boundary runs the full check.
_RECHECK_SECONDS = 0.1


def stage_name(token: str) -> str:
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise ValueError("invalid snapshot scratch token")
    return f"{_PREFIX}{token}.sqlite"


def collection_build_name(token: str) -> str:
    return stage_name(token).removesuffix(".sqlite") + ".build.sqlite"


def prepare_collection_build(vault_root: Path, token: str) -> held_fs.StableIdentity:
    """Exclusively allocate and flush a replica build before recording its identity."""
    leaf = collection_build_name(token)
    directory = state_paths.ensure_vault_state_dir(vault_root)
    with held_fs.acquire(directory).require() as filesystem:
        with filesystem.parent(".", access="flush").require() as parent:
            state_paths.validate_vault_state_directory(vault_root, directory)
            _require_current_parent(filesystem, parent, directory, ".")
            with filesystem.file(parent, leaf, create=True, exclusive=True).require() as build:
                filesystem.flush_directory(parent).require()
                return build.identity


def remove_collection_build(vault_root: Path, token: str, identity: held_fs.StableIdentity | None) -> None:
    """Retire the external build owned by a recorded replica staging attempt."""
    if identity is None:
        return
    leaf = collection_build_name(token)
    directory = state_paths.validate_vault_state_directory(vault_root, state_paths.vault_state_dir(vault_root))
    try:
        directory.lstat()
    except FileNotFoundError:
        return
    with held_fs.acquire(directory).require() as filesystem:
        with filesystem.parent(".", access="flush").require() as parent:
            result = filesystem.file(parent, leaf, access="mutate")
            if result.ok:
                with result.require() as build:
                    if build.identity != identity or identity.link_count != 1:
                        return
                    state_paths.validate_vault_state_directory(vault_root, directory)
                    _require_current_parent(filesystem, parent, directory, ".")
                    filesystem.unlink(build).require()
            elif result.error.code != "MISSING":
                raise result.error
            filesystem.flush_directory(parent).require()


def _file_chunks(descriptor: int, check: Callable[[], None] | None = None) -> Iterator[bytes]:
    os.lseek(descriptor, 0, os.SEEK_SET)
    while chunk := os.read(descriptor, 1024 * 1024):
        if check is not None:
            check()
        yield chunk


def _file_sha256(descriptor: int, check: Callable[[], None] | None = None) -> str:
    digest = hashlib.sha256()
    for chunk in _file_chunks(descriptor, check):
        digest.update(chunk)
    return digest.hexdigest()


def _require_current_parent(
    filesystem: held_fs.HeldFilesystem, parent: held_fs.HeldDirectory, root: Path, relative: str,
) -> None:
    # Compare the entire named chain to the original anchor without probing the volume again.
    with held_fs._backend().acquire(root, capability=filesystem.capabilities).require() as named:
        with named.parent(relative).require() as current:
            if not held_fs._same_file_identity(current.identity, parent.identity):
                raise held_fs.HeldFsError("IDENTITY_CHANGED", "snapshot directory identity changed")
            named.validate_directory(current, require_name=relative != ".").require()


def _require_named_file(
    filesystem: held_fs.HeldFilesystem, parent: held_fs.HeldDirectory, leaf: str, identity: held_fs.StableIdentity,
) -> None:
    with filesystem.file(parent, leaf, access="identity").require() as current:
        if current.identity != identity or identity.link_count != 1:
            raise held_fs.HeldFsError("IDENTITY_CHANGED", "snapshot file identity changed")


def _require_absent(
    filesystem: held_fs.HeldFilesystem, parent: held_fs.HeldDirectory, leaves: Iterator[str],
) -> None:
    for leaf in leaves:
        existing = filesystem.file(parent, leaf, access="identity")
        if existing.ok:
            existing.require().close()
            raise connection.CollectionStoreError(
                "COLLECTION_SNAPSHOT_INVALID", "snapshot scratch family already exists"
            )
        if existing.error.code != "MISSING":
            raise existing.error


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
        with connection.checked_sql(destination, paced_check):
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
                destination.execute(f"INSERT INTO main.{_quoted(name)}({listed}) SELECT {listed} FROM live.{_quoted(name)}")
                check()
            # The local file identities have no meaning in a copy used for adoption.
            destination.execute("DELETE FROM main.store_meta WHERE key=?", (schema.META_PENDING_REPLICA_CUSTODY,))
            # A copied index's state rows would read as built on the restored store; the
            # declarations copy as warming so the restored store's backfill builds them.
            if "item_reference_state" in copied:
                destination.execute("UPDATE item_reference_state SET built_through=0, ready=0")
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
    build_identity: held_fs.StableIdentity | None = None,
    stage_boundary: Callable[[], AbstractContextManager[Callable[[held_fs.StableIdentity], None]]] | None = None,
) -> Iterator[SnapshotArtifact]:
    """Stage the live vault store as the collection replica: its collection data without store mode's tables.

    The copy has the live store's schema, so it adopts as a store of that schema. It carries every
    collection row and none of the pages, lexical rows or graph rows that a store-mode vault keeps.
    In file mode those tables are empty, so the copy holds the same data as ``staged_snapshot``.
    """
    with _staged_copy(
        _collection_fill(connection.store_path(vault_root)), directory=directory, deadline=deadline,
        cancelled=cancelled, scratch_token=scratch_token, cleanup=cleanup, collection_vault=vault_root.resolve(),
        workspace_identity=workspace_identity, build_identity=build_identity, stage_boundary=stage_boundary,
    ) as artifact:
        yield artifact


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
    collection_vault: Path | None = None,
    workspace_identity: held_fs.StableIdentity | None = None,
    build_identity: held_fs.StableIdentity | None = None,
    stage_boundary: Callable[[], AbstractContextManager[Callable[[held_fs.StableIdentity], None]]] | None = None,
) -> Iterator[SnapshotArtifact]:
    """Yield a closed, fsynced copy in the caller's existing private directory.

    ``fill(destination, check, paced_check)`` writes the scratch database; this stages, validates and
    fsyncs whatever it wrote. This trusted internal API authorizes only its unique scratch family. The
    caller owns staging-directory access and any later destination publication.
    ``deadline`` is an absolute monotonic cooperative limit; OS I/O can block.
    ``cancelled`` (the caller's custody and fencing check) may raise its own error.
    It runs at every phase boundary, and at most every ``_RECHECK_SECONDS`` within a
    phase. A passed deadline raises ``TimeoutError`` (COLLECTION_SNAPSHOT_DEADLINE),
    never COLLECTION_SNAPSHOT_INVALID.
    ``fill`` opens and closes whatever it reads the live store through: a reader for the backup, an attached
    database for the collection copy. This function owns only the scratch database's connection.
    A collection replica attaches the source read-only in a private SQLite workspace.
    The build's held allocation moves to the stage or supplies the bytes for a cross-volume copy.
    Publication passes ``cleanup=False`` because its durable intent owns scratch;
    context exit then closes handles and leaves retirement to witnessed recovery.
    """
    checked_at = 0.0

    def check() -> None:
        nonlocal checked_at
        if time.monotonic() >= deadline:
            raise TimeoutError("COLLECTION_SNAPSHOT_DEADLINE: snapshot staging deadline elapsed")
        if cancelled is not None and cancelled():
            raise connection.CollectionStoreError(
                "COLLECTION_SNAPSHOT_CANCELLED", "snapshot staging was cancelled"
            )
        checked_at = time.monotonic()

    def paced_check() -> None:
        now = time.monotonic()
        if now >= deadline:
            raise TimeoutError("COLLECTION_SNAPSHOT_DEADLINE: snapshot staging deadline elapsed")
        if now - checked_at >= _RECHECK_SECONDS:
            check()

    check()
    token = scratch_token if scratch_token is not None else secrets.token_hex(16)
    leaf = stage_name(token)
    if collection_vault is not None and build_identity is None and not cleanup:
        raise ValueError("a durable replica stage requires a recorded build identity")
    if workspace_identity is None:
        directory = Path(directory).resolve(strict=True)
        filesystem_root, parent_relative = directory, "."
    else:
        assert collection_vault is not None
        filesystem_root = collection_vault
        parent_relative = Path(directory).relative_to(filesystem_root).as_posix()
    path = directory / leaf
    owner_descriptor = reserved_paths.REPLICA_DESCRIPTOR_ID
    relative = (
        path.relative_to(collection_vault).as_posix()
        if collection_vault is not None and path.is_relative_to(collection_vault) else None
    )
    if relative is not None and reserved_paths.classify_logical(relative).descriptor_id != owner_descriptor:
        raise ValueError("a vault-local replica stage needs a reserved replica path")

    def stage_identity_scope():
        return (nullcontext() if relative is None else
                reserved_paths._identity_coordination_scope(
                    collection_vault, descriptor_ids=(owner_descriptor,), deadline=deadline,
                ))

    @contextmanager
    def stage_name_change():
        with reserved_paths._subsystem_authority_scope("collection_store.replica"):
            with stage_identity_scope() if stage_boundary is None else stage_boundary() as record:
                try:
                    yield record
                except BaseException:
                    if relative is not None:
                        reserved_paths.invalidate_identity_catalogue(collection_vault)
                    raise

    owned_file = None
    owns_companions = False
    cleanup_digest = None

    def own_stage(file: held_fs.HeldFile) -> None:
        nonlocal owned_file
        owned_file = file
        if relative is not None:
            reserved_paths._publish_owner_identity_delta(
                collection_vault, owner_descriptor, put={relative: file.identity}, remove={},
            )

    with ExitStack() as staging, held_fs.acquire(filesystem_root).require() as filesystem:
        with filesystem.parent(parent_relative, access="flush" if collection_vault is not None else "read").require() as parent:
            if workspace_identity is not None and not held_fs._same_file_identity(parent.identity, workspace_identity):
                raise connection.CollectionStoreError(
                    "COLLECTION_STORE_CUSTODY_UNVERIFIED", "publication workspace identity changed",
                )
            try:
                check()
                database_path = path
                build = None
                if collection_vault is None:
                    # Retain the original inode so an unlinked name cannot reuse it.
                    with stage_name_change():
                        own_stage(filesystem.file(
                            parent, path.name, create=True, exclusive=True
                        ).require())
                    _require_absent(filesystem, parent, (leaf + suffix for suffix in _COMPANIONS))
                    owns_companions = True
                else:
                    _require_absent(filesystem, parent, (leaf + suffix for suffix in ("", *_COMPANIONS)))
                    private_root = (state_paths.ensure_vault_state_dir(collection_vault) if build_identity is None else
                                    state_paths.validate_vault_state_directory(
                                        collection_vault, state_paths.vault_state_dir(collection_vault)))
                    database_path = private_root / collection_build_name(token)
                    build_fs = staging.enter_context(held_fs.acquire(private_root).require())
                    build_parent = staging.enter_context(build_fs.parent(".", access="flush").require())
                    state_paths.validate_vault_state_directory(collection_vault, private_root)
                    _require_current_parent(build_fs, build_parent, private_root, ".")
                    build = staging.enter_context(build_fs.file(
                        build_parent, database_path.name, access="write",
                        create=build_identity is None, exclusive=build_identity is None,
                    ).require())
                    if build_identity is None:
                        build_identity = build.identity
                        staging.callback(remove_collection_build, collection_vault, token, build_identity)
                        build_fs.flush_directory(build_parent).require()
                    if build.identity != build_identity or build_identity.link_count != 1 or build.version().size != 0:
                        raise held_fs.HeldFsError("IDENTITY_CHANGED", "replica build identity changed")
                    _require_absent(build_fs, build_parent, (database_path.name + suffix for suffix in _COMPANIONS))
                check()
                if build is not None:
                    _require_current_parent(build_fs, build_parent, private_root, ".")
                    _require_named_file(build_fs, build_parent, database_path.name, build.identity)
                with closing(sqlite3.connect(
                    f"{database_path.as_uri()}?mode=rw" if build is not None else path,
                    uri=build is not None,
                    isolation_level=None, timeout=_BUSY_TIMEOUT_MS / 1000,
                )) as destination:
                    check()
                    if build is not None:
                        _require_current_parent(build_fs, build_parent, private_root, ".")
                        _require_named_file(build_fs, build_parent, database_path.name, build.identity)
                        # A stage is unpublished and validated before the swap. Avoid a rollback
                        # journal so the long copy creates no additional private names.
                        if destination.execute("PRAGMA journal_mode=OFF").fetchone() != ("off",):
                            raise connection.CollectionStoreError(
                                "COLLECTION_SNAPSHOT_INVALID", "replica staging requires a companion-free copy",
                            )
                    fill(destination, check, paced_check)
                    check()
                    before_validation = build.version() if build is not None else None
                    with connection.checked_sql(destination, paced_check):
                        version = schema.schema_version(destination) if preserve_schema else None
                        metadata = _validate(destination, check, version=version)
                    if build is not None and build.version() != before_validation:
                        raise held_fs.HeldFsError("IDENTITY_CHANGED", "replica build changed during validation")
                # Windows can update the build's timestamps as the SQLite writer closes.
                validated = build.version() if build is not None else None
                check()
                if build is None:
                    if any(path.with_name(leaf + suffix).exists() for suffix in _COMPANIONS):
                        raise connection.CollectionStoreError(
                            "COLLECTION_SNAPSHOT_INVALID", "snapshot requires SQLite companions"
                        )
                    owns_companions = False
                    with filesystem.file(parent, leaf, access="write").require() as file:
                        if file.identity != owned_file.identity:
                            raise connection.CollectionStoreError(
                                "COLLECTION_SNAPSHOT_INVALID", "snapshot file identity changed"
                            )
                        digest = _file_sha256(file.descriptor, paced_check)
                        size = os.fstat(file.descriptor).st_size
                        check()
                        os.fsync(file.descriptor)
                else:
                    _require_absent(build_fs, build_parent, (database_path.name + suffix for suffix in _COMPANIONS))
                    size = validated.size
                    if not size or size != before_validation.size:
                        raise held_fs.HeldFsError("IDENTITY_CHANGED", "replica build was not validated")
                    digest = None
                    renamed = False
                    if build.identity.device == parent.identity.device:
                        digest = _file_sha256(build.descriptor, paced_check)
                        os.fsync(build.descriptor)
                    check()
                    with stage_name_change() as record:
                        _require_current_parent(build_fs, build_parent, private_root, ".")
                        _require_current_parent(filesystem, parent, filesystem_root, parent_relative)
                        _require_named_file(build_fs, build_parent, database_path.name, build.identity)
                        _require_absent(filesystem, parent, (leaf + suffix for suffix in _COMPANIONS))
                        if build.version() != validated:
                            raise held_fs.HeldFsError("IDENTITY_CHANGED", "validated replica build changed")
                        if digest is not None:
                            # Windows SQLite does not share DELETE. Open rename access only after SQL closes.
                            with build_fs.file(build_parent, database_path.name, access="mutate").require() as movable:
                                if movable.version() != validated:
                                    raise held_fs.HeldFsError("IDENTITY_CHANGED", "replica build changed before moving")
                                moved = build_fs.rename(movable, parent, leaf, destination_filesystem=filesystem)
                            if moved.ok:
                                staged = filesystem.file(parent, leaf).require()
                                if staged.identity != validated.identity:
                                    staged.close()
                                    raise held_fs.HeldFsError("IDENTITY_CHANGED", "renamed replica stage changed")
                                own_stage(staged)
                                after_move = owned_file.version()
                                if (after_move.size, after_move.mtime_ns) != (validated.size, validated.mtime_ns):
                                    raise held_fs.HeldFsError("IDENTITY_CHANGED", "replica build changed during the move")
                                renamed = True
                            elif moved.error.code != "CROSS_DEVICE":
                                raise moved.error
                            else:
                                digest = None
                        if digest is None:
                            own_stage(filesystem.file(parent, leaf, access="write", create=True, exclusive=True).require())
                            if record is not None:
                                record(owned_file.identity)
                    if digest is None:
                        copied = hashlib.sha256()

                        def chunks() -> Iterator[bytes]:
                            for chunk in _file_chunks(build.descriptor, paced_check):
                                copied.update(chunk)
                                yield chunk

                        check()
                        filesystem.write(owned_file, held_fs.Chunks(chunks)).require()
                        after_write = owned_file.version()
                        digest = _file_sha256(owned_file.descriptor, paced_check)
                        check()
                        if (digest != copied.hexdigest() or after_write.size != size
                                or owned_file.version() != after_write or build.version() != validated):
                            raise held_fs.HeldFsError("IDENTITY_CHANGED", "replica build changed during transfer")
                        _require_current_parent(build_fs, build_parent, private_root, ".")
                        _require_named_file(build_fs, build_parent, database_path.name, build.identity)
                    if not renamed or not filesystem.name_changes_flush_parents:
                        filesystem.flush_directory(parent).require()
                    if renamed and not build_fs.name_changes_flush_parents:
                        build_fs.flush_directory(build_parent).require()
                    check()
                    _require_current_parent(filesystem, parent, filesystem_root, parent_relative)
                    _require_named_file(filesystem, parent, leaf, owned_file.identity)
                    if owned_file.version() != (after_move if renamed else after_write):
                        raise held_fs.HeldFsError("IDENTITY_CHANGED", "replica stage changed before publication")
                if build is None:
                    check()
                staging.close()
                if build is not None and not renamed and not cleanup:
                    remove_collection_build(collection_vault, token, build_identity)
                cleanup_digest = digest
                yield SnapshotArtifact(
                    path=path,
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
            finally:
                try:
                    if owned_file is not None and cleanup:
                        with reserved_paths._subsystem_authority_scope("collection_store.replica"), stage_identity_scope():
                            for suffix in ("", *(_COMPANIONS if owns_companions else ())):
                                current = filesystem.file(parent, path.name + suffix, access="mutate")
                                if current.error is not None and current.error.code == "MISSING":
                                    continue
                                if cleanup_digest is not None and current.error is not None:
                                    continue
                                with current.require() as file:
                                    if suffix == "" and not held_fs._same_file_identity(file.identity, owned_file.identity):
                                        continue
                                    if suffix == "" and cleanup_digest is not None:
                                        # Keep foreign input that replaced the original bytes.
                                        try:
                                            if _file_sha256(file.descriptor) != cleanup_digest:
                                                continue
                                        except OSError:
                                            continue
                                    try:
                                        filesystem.unlink(file).require()
                                        if suffix == "" and relative is not None:
                                            reserved_paths._publish_owner_identity_delta(
                                                collection_vault, owner_descriptor, put={}, remove={relative: owned_file.identity},
                                            )
                                    except BaseException:
                                        if relative is not None:
                                            reserved_paths.invalidate_identity_catalogue(collection_vault)
                                        raise
                finally:
                    if owned_file is not None:
                        owned_file.close()
