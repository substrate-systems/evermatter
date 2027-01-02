"""Background verification of stored originals (OpenSpec change `verify-stored-originals`).

A stored original is a file that a binding names with its path and SHA-256: a sidecar's
`binary_sha256`, a member manifest's pool blob, or the text that an imported Source page
fences under its `original_sha256`. Nothing read those bytes again after the write, so a
corrupted, edited or deleted original went unnoticed until someone opened it.

One daemon thread walks the bindings into this module's table at start and then once a day,
and runs a pass every hour. A pass stats every known original, hashes at once a file whose
identity changed, and re-hashes the rest, oldest verification first, within a byte budget and
under a read-rate cap. A damaged original is restored only from a copy whose bytes hash to its
binding; its changed bytes go to Trash. A missing original is restored only from a kept copy that an
operator's offer left in private state, at the place its filing reads it (OpenSpec change
`restore-original-from-operator-offer`). A damaged text original is reported and never restored.

The table is private state of the vault, keyed by vault path and payload SHA-256. It never
holds the expected hash: that always comes from the binding, so a lost table costs only
verification times, and the next walk rebuilds it.
"""

from __future__ import annotations

import datetime as dt
import errno
import gzip
import hashlib
import json
import logging
import os
import secrets
import sqlite3
import stat
import threading
import time
import zlib
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

from . import (
    foreground_priority,
    held_fs,
    originals,
    private_state,
    reserved_paths,
    state_paths,
    trash_metadata,
)
from .cli_ops import OpError
from .governance.principal import owner_local_thread
from .import_stage import Identity

log = logging.getLogger(__name__)

STORE_DIRNAME = "original-fixity"
TABLE_NAME = "fixity.sqlite"
SCHEMA_VERSION = 1

# Row states and causes are the closed protocol values of spec original-fixity, not vault vocabulary.
UNVERIFIED = "unverified"
VERIFIED = "verified"
RESTORED = "restored"
MISSING = "missing"
CORRUPT_NO_COPY = "corrupt_no_copy"
EVICTED = "evicted"
# A text original whose fenced text has never hashed to its binding: no evidence of damage, so no alarm.
# Source pages rendered before 2026-10-25 fenced trimmed text, whose hash can never match the untrimmed file.
UNMATCHED = "unmatched"
EDITED = "edited"  # the file's identity changed since its last verification
CORRUPTED = "corrupted"  # the identity is the recorded one, so no write explains the change
UNKNOWN_CAUSE = "unknown"  # no identity was recorded before the change, as after a table rebuild

# How a row's payload is read: a whole file, a gzip pool blob, or the text a Source page fences.
# A closed set this module implements, one reader each.
FILE = "file"
BLOB = "blob"
TEXT = "text"

# Where a matching copy lives, in the order a restore tries them (design D5). Closed protocol tokens.
MEDIA_STORE = "media_store"  # the pointer of the store that serves eviction; REPLICA names every other store's copy
REPLICA = "replica"
POOL_BLOB = "pool_blob"
STORED_ORIGINAL = "stored_original"
LOCAL_IMPORT = "local_import"
KEPT_COPY = "kept_copy"  # the copy kept in private state: one that an attempt could not put in place, or an operator's offer
SHARED_ORIGINAL = "shared_original"  # the shared pool object that a filing reads once its damaged file is in Trash
IMPORT_AGAIN = "import_again"  # a text original's outside file, which only a new import brings back
VAULT_STORE = "vault_store"  # in store mode, the store's own page, which still fences the expected text
# The copies whose path is a vault path; the others name a file outside the vault.
_VAULT_COPIES = (MEDIA_STORE, POOL_BLOB, STORED_ORIGINAL, VAULT_STORE)

# The readiness block's states: a count after a recent pass, none before one or after a stale one, or none when off.
SIGNAL_MEASURED = "measured"
SIGNAL_UNKNOWN = "unknown"
SIGNAL_OFF = "off"

# The states that need the owner's action; the Cloud readiness count holds exactly these (D9).
UNRESOLVED = (MISSING, CORRUPT_NO_COPY)
# The states the owner's attention lists; a restore is reported but needs no action.
REPORTED = (RESTORED, MISSING, CORRUPT_NO_COPY)
# Rows whose bytes may restore another row; a copy is hashed again before use.
_PRESENT = (UNVERIFIED, VERIFIED, RESTORED)
_STATES = (UNVERIFIED, VERIFIED, RESTORED, MISSING, CORRUPT_NO_COPY, EVICTED, UNMATCHED)

# Defaults until task 5.1 measures them; each has an environment setting (design D4).
DEFAULT_PASS_SECONDS = 3600.0
DEFAULT_CYCLE_DAYS = 30.0
DEFAULT_READ_MIB_PER_SECOND = 32.0
DEFAULT_WALK_SECONDS = 86400.0
#: The least a pass may re-hash, so a small vault still finishes its cycle.
BUDGET_FLOOR_BYTES = 64 * 1024**2
_CHUNK = 1024 * 1024
_SQLITE_TIMEOUT_SECONDS = 5.0
#: A kept copy is named by the binding SHA-256 it hashes to, so a row has at most one.
_KEPT_SUFFIX = ".kept"
#: The codes of a route's `refused` field, why fixity will not use a kept copy again (design D5): the failures of the
#: copy below, and these two.
COMPANION_RETIRED = "companion_retired"  # the missing row's filing was retired to Trash, so no filing reads its bytes
READ_BACK_FAILED = "read_back_failed"  # the restore completed, but the original did not hash to its binding afterwards
_HASH_MISMATCH = "hash_mismatch"
_UNREADABLE = "unreadable"
_NOT_REGULAR = "not_regular"
#: The failures of a kept copy itself: one that fails the same way again, so fixity refuses it until a new offer.
#: Any other failure to stage it (a full disk, say) is no fault of the copy and is tried again.
_KEPT_FAULTS = frozenset({_HASH_MISMATCH, _UNREADABLE, _NOT_REGULAR})


class _Undecodable(Exception):
    """A Source page that no longer fences its text in the format the import wrote."""


# Payload decoders raise these for bytes that no longer decode; no binding's hash can match them.
_UNDECODABLE = (_Undecodable, UnicodeError, EOFError, zlib.error, gzip.BadGzipFile)

_ROW_COLUMNS = "path, sha256, kind, binding, size, stored, identity, state, cause, route, verified_at"
#: The rows that a kept copy can serve. The one literal that the index and `_KEPT_NEEDED` share: SQLite uses a partial
#: index only when the query states its condition.
_RESTORABLE = f"state IN ('{CORRUPT_NO_COPY}', '{MISSING}')"
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS originals ("
    " path TEXT NOT NULL, sha256 TEXT NOT NULL, kind TEXT NOT NULL, binding TEXT NOT NULL,"
    " size INTEGER, stored INTEGER NOT NULL DEFAULT 0, identity TEXT, state TEXT NOT NULL,"
    " cause TEXT, route TEXT NOT NULL DEFAULT '[]', verified_at REAL, PRIMARY KEY (path, sha256))",
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    # The rows that hold a kept copy, by digest: the few unresolved ones, so it costs the walk's inserts nothing. A
    # change of this index is no change of the schema version, which would re-hash every original in every cell.
    "DROP INDEX IF EXISTS originals_unresolved",
    f"CREATE INDEX IF NOT EXISTS originals_restorable ON originals(sha256) WHERE {_RESTORABLE}",
)


def disabled() -> bool:
    """True when the operator stopped fixity: a rollback lever, not a gate."""
    return bool(os.environ.get("EVERMATTER_DISABLE_ORIGINAL_FIXITY"))


def setting(name: str, default: float) -> float:
    """A positive number from the environment, or the default when unset or unusable."""
    try:
        value = float(os.environ.get(name) or default)
    except ValueError:
        return default
    return value if value > 0 else default


def pass_seconds() -> float:
    return setting("EVERMATTER_ORIGINAL_FIXITY_PASS_SECONDS", DEFAULT_PASS_SECONDS)


def cycle_seconds() -> float:
    return setting("EVERMATTER_ORIGINAL_FIXITY_CYCLE_DAYS", DEFAULT_CYCLE_DAYS) * 86400.0


def read_rate() -> float:
    """The read-rate cap in bytes per second."""
    return setting("EVERMATTER_ORIGINAL_FIXITY_READ_MIB_PER_SECOND", DEFAULT_READ_MIB_PER_SECOND) * 1024**2


def walk_seconds() -> float:
    return setting("EVERMATTER_ORIGINAL_FIXITY_WALK_SECONDS", DEFAULT_WALK_SECONDS)


# --- the table ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    path: str  # vault-relative payload file; the Source page itself for a text original
    sha256: str  # the hash the binding names
    kind: str
    binding: str  # vault-relative sidecar, manifest or Source page that names the hash
    size: int | None  # payload bytes, from the binding or the last hash
    stored: bool  # the binding names a stored version, so absence may be eviction
    identity: Identity | None  # the file's stat identity when it was last hashed
    state: str
    cause: str | None
    route: list[dict[str, str]]
    verified_at: float | None

    @classmethod
    def of(cls, values: tuple) -> Row:
        path, sha256, kind, binding, size, stored, identity, state, cause, route, verified_at = values
        return cls(path, sha256, kind, binding, size, bool(stored),
                   Identity.read(json.loads(identity)) if identity else None,
                   state, cause, json.loads(route), verified_at)


def table_path(vault: Path) -> Path:
    """Where the table lives; this computes the path and creates nothing."""
    return state_paths.vault_state_dir(Path(vault)) / STORE_DIRNAME / TABLE_NAME


def _connect(vault: Path) -> sqlite3.Connection:
    """Open the table for writing; a table of another schema starts again, every row unverified."""
    path = private_state.store(vault, STORE_DIRNAME) / TABLE_NAME
    new = not path.exists()
    connection = sqlite3.connect(path, timeout=_SQLITE_TIMEOUT_SECONDS)
    try:
        if new:
            connection.execute("PRAGMA journal_mode=WAL")
        # A power loss can drop the last verification times, which costs one more hash and no wrong answer.
        connection.execute("PRAGMA synchronous=NORMAL")
        for statement in _SCHEMA:
            connection.execute(statement)
        found = connection.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
        if found is None or found[0] != json.dumps(SCHEMA_VERSION):
            with connection:
                connection.execute("DELETE FROM originals")
                connection.execute("DELETE FROM meta")
                _set_meta(connection, schema=SCHEMA_VERSION)
    except BaseException:
        connection.close()
        raise
    return connection


def _reader(vault: Path, *, timeout: float = _SQLITE_TIMEOUT_SECONDS) -> sqlite3.Connection | None:
    """A read-only connection, or None when no table of this schema exists. It creates nothing."""
    path = table_path(vault)
    if not path.is_file():
        return None
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=timeout)
    try:
        found = connection.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
    except sqlite3.OperationalError:
        found = None  # a table file this version never finished creating
    if found is None or found[0] != json.dumps(SCHEMA_VERSION):
        connection.close()
        return None
    return connection


def verified_local_files(vault: Path, wanted: Iterable[tuple[str, str, str]], *, deadline: float) -> frozenset[str]:
    """Reuse fixity evidence for exact unchanged files in a bounded caller-selected page."""
    from . import vault as vault_files

    keys = tuple(wanted)
    remaining = deadline - time.monotonic()
    if not keys or remaining <= 0 or not vault_files.STAT_GENERATION_TRUSTED:
        return frozenset()
    try:
        reader = _reader(vault, timeout=min(remaining, 0.05))
        if reader is None:
            return frozenset()
        with closing(reader):
            rows = reader.execute(
                f"SELECT {_ROW_COLUMNS} FROM originals WHERE (path, sha256, binding) IN "
                "(SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]'), json_extract(value, '$[2]') "
                "FROM json_each(?)) AND kind = ? AND state = ? AND verified_at IS NOT NULL",
                (json.dumps(keys), FILE, VERIFIED),
            ).fetchall()
    except (OSError, sqlite3.Error):
        return frozenset()
    found = set()
    for record in rows:
        if time.monotonic() >= deadline:
            break
        try:
            row = Row.of(record)
            with _held(vault, row) as source:
                if row.identity == Identity.of(os.fstat(source.stream.fileno())):
                    found.add(row.path)
        except (_Absent, _Unreadable, OSError, TypeError, ValueError):
            continue
    return frozenset(found)


def _meta(connection: sqlite3.Connection) -> dict[str, Any]:
    return {key: json.loads(value) for key, value in connection.execute("SELECT key, value FROM meta")}


def _set_meta(connection: sqlite3.Connection, **values: object) -> None:
    connection.executemany(
        "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        [(key, json.dumps(value)) for key, value in values.items()])


def _rows(vault: Path) -> list[Row]:
    with closing(_connect(vault)) as connection:
        return [Row.of(values) for values in connection.execute(f"SELECT {_ROW_COLUMNS} FROM originals ORDER BY path")]


def _record(vault: Path, row: Row, *, state: str, identity: Identity | None, cause: str | None = None,
            route: list[dict[str, str]] | None = None, size: int | None = None, verified: bool = False) -> None:
    with closing(_connect(vault)) as connection, connection:
        connection.execute(
            "UPDATE originals SET state = ?, cause = ?, route = ?, identity = ?, size = COALESCE(?, size),"
            " verified_at = CASE WHEN ? THEN ? ELSE verified_at END WHERE path = ? AND sha256 = ?",
            (state, cause, json.dumps(route or []), json.dumps(identity.record()) if identity else None, size,
             verified, time.time(), row.path, row.sha256),
        )


def _retire(vault: Path, row: Row) -> None:
    """Drop a row whose binding no longer names its hash; the next walk adds what it names now."""
    with closing(_connect(vault)) as connection, connection:
        connection.execute("DELETE FROM originals WHERE path = ? AND sha256 = ?", (row.path, row.sha256))


# --- the binding walk --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Found:
    path: str
    sha256: str
    kind: str
    binding: str
    size: int | None
    stored: bool
    evicted: bool


def _bindings(vault: Path) -> Iterator[_Found]:
    """Every original a binding names: sidecars, member manifests, and fenced text originals.

    These are the walks that already exist; none reads a derived index.
    """
    from . import adoption_plan, archive_members, media_store
    from .backfill import iter_kb_files
    from .vault import kb_root

    for snapshot in media_store.bound_originals(vault):
        assert snapshot.binary_sha256 is not None  # bound_originals yields only hash-bearing bindings
        yield _Found(snapshot.path.relative_to(vault).as_posix(), snapshot.binary_sha256, FILE,
                     snapshot.sidecar_path.relative_to(vault).as_posix(), snapshot.binary_size,
                     snapshot.reference is not None, snapshot.state == "evicted")
    for candidate in iter_kb_files(kb_root(vault)):
        if not candidate.name.endswith(archive_members.MANIFEST_SUFFIX):
            continue
        relative = candidate.relative_to(vault).as_posix()
        manifest = archive_members.read_manifest(vault, relative)  # checks its binding and each member's shape
        if manifest is None:
            continue
        family = PurePosixPath(relative).parent
        for member in manifest.members:
            yield _Found((family / member["blob"]).as_posix(), member["sha256"], BLOB, relative, member["bytes"],
                         False, False)
    for entry in adoption_plan.read_import_index(vault):
        # The parsed front matter decides, never the page body: a damaged fence must stay a text original.
        # The store lists a page before the page has a file, and only a file can be damaged.
        if (originals.is_sha256(entry.original_sha256) and entry.bound_original is None
                and os.path.lexists(vault / entry.path)):
            yield _Found(entry.path, str(entry.original_sha256), TEXT, entry.path, None, False, False)


def walk(vault: Path) -> int:
    """Fill the table from the bindings and retire each row no binding names; return the count found.

    Nothing is written until every binding is read, so a walk that stops retires nothing.
    """
    vault = Path(vault).resolve()
    found: dict[tuple[str, str], _Found] = {}
    try:
        for item in foreground_priority.yielding(_bindings(vault)):
            found.setdefault((item.path, item.sha256), item)
    except Exception as error:
        # Status names the failure; its counts read unknown until a walk succeeds again.
        with closing(_connect(vault)) as connection, connection:
            _set_meta(connection, walk_error=str(getattr(error, "code", None) or type(error).__name__))
        raise
    with closing(_connect(vault)) as connection, connection:
        known = set(connection.execute("SELECT path, sha256 FROM originals").fetchall())
        for key, item in found.items():
            if key in known:
                connection.execute(
                    "UPDATE originals SET kind = ?, binding = ?, stored = ?,"
                    " state = CASE WHEN ? THEN ? ELSE state END WHERE path = ? AND sha256 = ?",
                    (item.kind, item.binding, int(item.stored), item.evicted, EVICTED, *key))
            else:
                connection.execute(
                    "INSERT INTO originals(path, sha256, kind, binding, size, stored, state) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (*key, item.kind, item.binding, item.size, int(item.stored),
                     EVICTED if item.evicted else UNVERIFIED))
        connection.executemany("DELETE FROM originals WHERE path = ? AND sha256 = ?", known - found.keys())
        _set_meta(connection, walk_at=time.time(), walk_error=None)
    return len(found)


def _still_bound(vault: Path, row: Row, reads: _Reads | None = None) -> bool | None:
    """Whether the row's binding still names its path and hash; None when the binding could not be read.

    `reads` lends a pass's manifests read once; a check under the vault guard passes none and reads afresh.
    """
    from . import adoption_plan

    if row.kind == FILE:
        try:
            return originals.original_state(vault, row.path).binary_sha256 == row.sha256
        except ValueError:
            return False
        except reserved_paths.ReservedPathLeafError as error:
            return False if error.code == "MISSING" else None
    if row.kind == BLOB:
        manifest = (reads or _Reads(vault)).manifest(row.binding)
        if manifest is None:
            # A manifest still on disk that does not read as one may be a passing refusal.
            return None if os.path.lexists(vault / row.binding) else False
        family = PurePosixPath(row.binding).parent
        return any(member["sha256"] == row.sha256 and (family / member["blob"]).as_posix() == row.path
                   for member in manifest.members)
    try:
        entries = adoption_plan.page_import_entries(vault, vault / row.path)
    except (OSError, held_fs.HeldFsError, reserved_paths.ReservedPathLeafError) as error:
        missing = isinstance(error, FileNotFoundError) or getattr(error, "code", None) == "MISSING"
        return False if missing else None
    return any(entry.original_sha256 == row.sha256 and entry.bound_original is None for entry in entries)


class _Reads:
    """What one pass reads once however many rows ask: member manifests, import journals and kept copies."""

    def __init__(self, vault: Path) -> None:
        self.vault = vault
        self.manifests: dict[str, Any] = {}
        self.journals: list[tuple[Path, str, int]] | None = None
        self._offers: dict[str, Identity] | None = None

    def offers(self) -> dict[str, Identity]:
        """The kept copies as the pass starts, by digest. A copy that arrives later waits for the next pass."""
        if self._offers is None:
            self._offers = _offers(self.vault)
        return self._offers

    def manifest(self, binding: str) -> Any:
        from . import archive_members

        if binding not in self.manifests:
            self.manifests[binding] = archive_members.read_manifest(self.vault, binding)
        return self.manifests[binding]

    def recorded_files(self) -> list[tuple[Path, str, int]]:
        from . import local_import

        if self.journals is None:
            self.journals = list(local_import.recorded_files(self.vault))
        return self.journals


# --- reading payloads --------------------------------------------------------------------------


class _Pace:
    """Keeps every read under the read-rate cap and yields to foreground work between chunks.

    Time spent elsewhere earns no burst: each chunk waits out its own share of the cap.
    """

    def __init__(self, rate: float) -> None:
        self.rate = rate
        self.due = 0.0

    def chunks(self, parts: Iterable[bytes]) -> Iterator[bytes]:
        for chunk in parts:
            yield chunk
            foreground_priority.yield_to_foreground()
            now = time.monotonic()
            self.due = max(self.due, now) + len(chunk) / self.rate
            foreground_priority.wait_for_retry(self.due - now)


class _Absent(Exception):
    """The payload file is not there."""


class _Unreadable(Exception):
    """The payload could not be read this pass; the row keeps its state until the next one."""


def _open(vault: Path, row: Row):
    # A pooled filing keeps no file at its logical path: its bytes are the shared pool object, opened behind the binding.
    # The hash judges every byte, so an object of the wrong size opens and reads as damaged.
    if row.kind == FILE:
        snapshot = originals.pooled(vault, row.path)
        if snapshot is not None:
            from . import media_store

            return media_store._open_local_original(vault, row.path, snapshot, check_size=False)
    # A blob or text path came from a walk of the disk, so it opens as spelled there; a sidecar path as bound.
    return reserved_paths.open_generic_binary(vault, row.path, physical=row.kind != FILE)


@contextmanager
def _held(vault: Path, row: Row) -> Iterator[reserved_paths.GenericBinarySource]:
    """The row's file, held; a missing file raises `_Absent`, any other refusal `_Unreadable`."""
    try:
        with _open(vault, row) as source:
            yield source
    except reserved_paths.ReservedPathLeafError as error:
        if error.code == "MISSING":
            raise _Absent from None
        raise _Unreadable(error.code) from None
    except ValueError:
        # An unreadable pool format marker: the row keeps its state until the layout reads again.
        raise _Unreadable("the shared original pool is unreadable") from None


def _file_text(page: bytes) -> str | None:
    """The original text that a Source page's file fences, or None when the file is not in the import's format.

    The file is judged in store mode too: this check looks for damage and outside edits of the vault's files, and the
    route names the store's own page as the good copy. The projector ends the file of a page that has relationships
    with a block that is no part of the original. Only that last block is set aside, and only when the whole page is not
    in the format: an imported text can itself hold such a block, or a line of one.
    """
    from . import adopt
    from .vault_store import relationship_files

    text = adopt.text_source_body(page.decode("utf-8"))
    if text is not None:
        return text
    try:
        return adopt.text_source_body(relationship_files.strip_last_block(page).decode("utf-8"))
    except OpError:
        return None  # The block is cut or edited, so it is not what the projector wrote.


def _parts(row: Row, stream: BinaryIO) -> Iterator[bytes]:
    """The bytes the binding hashes: the file, a pool blob's uncompressed member, or the fenced text."""
    if row.kind == TEXT:
        body = _file_text(stream.read())
        if body is None:
            raise _Undecodable
        yield body.encode("utf-8")
        return
    reader: BinaryIO = gzip.GzipFile(fileobj=stream, mode="rb") if row.kind == BLOB else stream
    while chunk := reader.read(_CHUNK):
        yield chunk


@dataclass(frozen=True)
class _Hashed:
    sha256: str | None  # None when the bytes no longer decode, which no binding's hash matches
    size: int
    version: held_fs.FileVersion  # the held version, for the re-check under the guard
    identity: Identity  # the stat identity, compared with the presence check's stat


def _hash(vault: Path, row: Row, pace: _Pace) -> _Hashed:
    digest, size, decoded = hashlib.sha256(), 0, True
    with _held(vault, row) as source:
        # From the held descriptor's stat, the source that the presence check's `lstat` is compared with.
        identity = Identity.of(os.fstat(source.stream.fileno()))
        try:
            for chunk in pace.chunks(_parts(row, source.stream)):
                digest.update(chunk)
                size += len(chunk)
        except _UNDECODABLE:
            decoded = False
    return _Hashed(digest.hexdigest() if decoded else None, size, source.version, identity)


def _version(vault: Path, row: Row) -> held_fs.FileVersion:
    with _held(vault, row) as source:
        return source.version


# --- the pass ----------------------------------------------------------------------------------


@dataclass
class PassResult:
    budget_bytes: int = 0
    rehashed_bytes: int = 0  # unchanged originals re-hashed within the budget
    changed_bytes: int = 0  # changed originals, hashed outside the budget
    outcomes: dict[str, int] = field(default_factory=dict)  # rows that reached each state this pass
    unreadable: int = 0
    rescheduled: int = 0
    restores_waiting: int = 0  # of `rescheduled`: the pass settled the original as missing, and only its restore waits


def budget_for(sizes: Iterable[int], *, interval: float, cycle: float) -> int:
    """The re-hash budget of one pass: the local bytes times its share of the cycle, with a floor."""
    return max(BUDGET_FLOOR_BYTES, int(sum(sizes) * interval / cycle))


def run_pass(vault: Path, *, budget: int | None = None, rate: float | None = None) -> PassResult:
    """Check every known original for presence and identity, then re-hash within the budget.

    `budget` and `rate` default to the configured ones; a caller passes them to bound one pass.
    """
    vault = Path(vault).resolve()
    rows = _rows(vault)
    with closing(_connect(vault)) as connection, connection:
        credit = int(_meta(connection).get("credit", 0))
        _set_meta(connection, pass_started_at=time.time())
    pace = _Pace(rate if rate is not None else read_rate())
    reads = _Reads(vault)
    result = PassResult()
    # Each present original with the size its presence check found: what its hash reads from disk,
    # a whole page for a text original and the compressed blob for a member.
    changed: list[tuple[Row, int]] = []
    steady: list[tuple[Row, int]] = []
    shared = _shares_originals(vault)
    for row in foreground_priority.yielding(rows):
        try:
            info = _stat(vault, row, shared)
        except FileNotFoundError:
            _absent(vault, row, result, pace, reads)
            continue
        except (OSError, _Unreadable):
            result.unreadable += 1
            continue
        if not stat.S_ISREG(info.st_mode):
            result.unreadable += 1
            continue
        if row.state == EVICTED:
            # The media store brought it back after checking its digest; it waits for its turn like any other.
            row = replace(row, state=UNVERIFIED)
            _record(vault, row, state=UNVERIFIED, identity=row.identity)
        # A row that a kept copy can repair is read outside the budget, as the operator's offer asks for (design D6).
        moved = (row.state == MISSING or (row.identity is not None and Identity.of(info) != row.identity)
                 or (row.state in UNRESOLVED and _offer(row, reads) is not None))
        (changed if moved else steady).append((row, info.st_size))
    for row, size in changed:
        if _verify(vault, row, pace, result, reads):
            result.changed_bytes += size
    result.budget_bytes = budget if budget is not None else budget_for(
        (size for _row, size in changed + steady), interval=pass_seconds(), cycle=cycle_seconds())
    available, carried = result.budget_bytes + credit, 0
    for row, size in sorted(steady, key=lambda item: (item[0].state != UNVERIFIED, item[0].verified_at or 0.0,
                                                      item[0].path)):
        if result.rehashed_bytes + size > available:
            # An original larger than one budget banks this pass's budget, so a later pass can afford it.
            carried = available if result.rehashed_bytes == 0 else 0
            break
        if _verify(vault, row, pace, result, reads):
            result.rehashed_bytes += size
    with closing(_connect(vault)) as connection, connection:
        unresolved = connection.execute(
            f"SELECT COUNT(*) FROM originals WHERE state IN ({_marks(UNRESOLVED)})", UNRESOLVED).fetchone()[0]
        _drop_unneeded_kept_copies(vault, connection)
        _set_meta(connection, credit=carried, pass_at=time.time(), unresolved=unresolved,
                  unreadable=result.unreadable, rescheduled=result.rescheduled,
                  undecided=result.unreadable + result.rescheduled - result.restores_waiting)
    return result


def _shares_originals(vault: Path) -> bool:
    """Whether the archive pools its originals, read once per pass; an unreadable marker answers yes, so each row names it."""
    from . import original_pool

    try:
        return original_pool.enabled(vault)
    except (ValueError, held_fs.HeldFsError):
        return True


def _stat(vault: Path, row: Row, shared: bool) -> os.stat_result:
    """The presence check's stat: the row's file, or the shared pool object of a pooled filing that has no file.

    A missing file and a missing pool object both raise `FileNotFoundError`. A pool object whose size differs from
    its binding is present, and its hash then reads it as damaged. An unreadable pool raises `_Unreadable`, so it
    reads as neither a missing original nor a retired binding. Only a pooled archive pays for the second look.
    """
    try:
        return os.lstat(vault / row.path)
    except FileNotFoundError:
        if row.kind != FILE or not shared:
            raise
        try:
            snapshot = originals.original_state(vault, row.path)
        except (ValueError, held_fs.HeldFsError):
            raise _Unreadable("the shared original is not readable as its binding") from None
        except reserved_paths.ReservedPathLeafError:
            raise FileNotFoundError(row.path) from None
        if snapshot.local_path is None:
            raise
        return os.lstat(snapshot.local_path)


def _marks(values: tuple[str, ...]) -> str:
    return ", ".join("?" for _ in values)


def _count(result: PassResult, state: str) -> None:
    result.outcomes[state] = result.outcomes.get(state, 0) + 1


def _absent(vault: Path, row: Row, result: PassResult, pace: _Pace, reads: _Reads) -> None:
    """Record a missing original, and restore it from the kept copy that an operator's offer left, when one serves it."""
    if row.state == EVICTED:
        _count(result, row.state)  # Reading an evicted original would download it, and the store holds it.
        return
    if row.state != MISSING:
        bound = _still_bound(vault, row, reads)
        if bound is None:
            result.rescheduled += 1  # The binding could not be read; the next pass asks again.
            return
        if not bound:
            _retire(vault, row)
            return
        if row.kind == FILE and originals.original_state(vault, row.path).state == "evicted":
            _record(vault, row, state=EVICTED, identity=row.identity)
            _count(result, EVICTED)
            return
        route = _copies(vault, row, reads)
        _record(vault, row, state=MISSING, identity=row.identity, route=route)
        row = replace(row, state=MISSING, route=route)
    offered = _offer(row, reads)
    if offered is None:
        if reads.offers().get(row.sha256) is None:
            _forget_gone_copy(vault, row)
        _count(result, MISSING)
    else:
        _restore_missing(vault, row, offered, pace, result)


def _forget_gone_copy(vault: Path, row: Row) -> None:
    """Drop a pending kept-copy entry whose copy someone deleted: it says the next check tries a copy that is gone.

    A refusal stays: it names the copy's identity, so it still tells the operator that copy will not be used.
    """
    route = [step for step in row.route if step.get("source") != KEPT_COPY or "refused" in step]
    if len(route) != len(row.route):
        _record(vault, row, state=row.state, identity=row.identity, cause=row.cause, route=route)


def _restore_missing(vault: Path, row: Row, offered: Identity, pace: _Pace, result: PassResult) -> None:
    """Restore a missing original from its kept copy where its filing reads it, or record why not (design D2, D3, D5).

    Every outcome is counted: a restore, or the row still missing with the kept copy refused or the pass rescheduled.
    """
    reading = _reading(vault, row)
    if reading is None:
        result.rescheduled += 1  # The binding changed or cannot be read: the next pass decides afresh.
    elif reading == originals.POOL_RETIRED:
        _refuse(vault, row, COMPANION_RETIRED, offered)  # No filing reads these bytes: writing them would revive a deletion.
    elif _restore_from_kept(vault, row, offered, reading, pace, result):
        return
    _count(result, MISSING)


def _restore_from_kept(vault: Path, row: Row, offered: Identity, reading: str, pace: _Pace, result: PassResult) -> bool:
    """Stage the kept copy, place it where the filing reads it and read it back; whether the row is restored."""
    copy = {"source": KEPT_COPY}
    try:
        staged = _stage(vault, row, copy, pace, offered=offered)
    except _Changed:
        result.rescheduled += 1  # A newer offer replaced the copy since the pass began.
        result.restores_waiting += 1
        return False
    if isinstance(staged, str):
        if staged in _KEPT_FAULTS:
            _refuse(vault, row, staged, offered)
        else:
            result.rescheduled += 1  # No fault of the copy: the next pass tries it again.
            result.restores_waiting += 1
            # The code is for the operator's runbook to read; it is no refusal, so the next pass tries again. A copy
            # that has gone leaves no entry: a stale code would send the operator to the volume, not to a new offer.
            route = [step for step in row.route if step.get("source") != KEPT_COPY]
            if os.path.lexists(kept_path(vault, row.sha256)):
                route.append({**copy, "failed": staged})
            _record(vault, row, state=MISSING, identity=row.identity, route=route)
        return False
    try:
        if reading == originals.POOL_OBJECT:
            _publish_pool_object(vault, row, staged)
        else:
            _place_at_path(vault, row, staged)
    except _Changed:
        result.rescheduled += 1  # The path or binding changed since the check: nothing moved.
        return False
    except (OSError, ValueError, held_fs.HeldFsError, reserved_paths.ReservedPathLeafError, OpError) as error:
        # The copy verified but could not be put in place: the row stays missing and the next pass tries again.
        code = getattr(error, "code", None) or type(error).__name__
        log.warning("original fixity: a restore failed: %s", code)
        result.rescheduled += 1
        result.restores_waiting += 1
        _record(vault, row, state=MISSING, identity=row.identity, route=[
            *(step for step in row.route if step.get("source") != KEPT_COPY), {**copy, "code": str(code)}])
        return False
    finally:
        staged.unlink(missing_ok=True)
    if (identity := _read_back(vault, row, pace)) is None:
        _refuse(vault, row, READ_BACK_FAILED, offered)  # Only an original that hashes to its binding is restored.
        return False
    _after_restore(vault, row)
    _record(vault, row, state=RESTORED, identity=identity, route=[copy], verified=True)
    _count(result, RESTORED)
    return True


def _verify(vault: Path, row: Row, pace: _Pace, result: PassResult, reads: _Reads) -> bool:
    """Hash one original and act on the answer; return whether its file was read."""
    try:
        hashed = _hash(vault, row, pace)
    except _Absent:
        _absent(vault, row, result, pace, reads)
        return False
    except _Unreadable:
        result.unreadable += 1
        return False
    if hashed.sha256 == row.sha256:
        _record(vault, row, state=VERIFIED, identity=hashed.identity, size=hashed.size, verified=True)
        _count(result, VERIFIED)
        return True
    cause = UNKNOWN_CAUSE if row.identity is None else (CORRUPTED if hashed.identity == row.identity else EDITED)
    confirmed = _confirm_damage(vault, row, hashed)
    if confirmed is None:
        result.rescheduled += 1
    elif not confirmed:
        _retire(vault, row)
    elif row.kind == TEXT and (row.state == UNMATCHED or (row.state == UNVERIFIED and row.verified_at is None)):
        # Only a text original that matched once can show damage; the check time keeps it in the cycle.
        _record(vault, row, state=UNMATCHED, identity=hashed.identity, verified=True)
        _count(result, UNMATCHED)
    elif row.kind == TEXT:
        # A repair would write the Source page, which the append-only guard forbids (D10).
        _record(vault, row, state=CORRUPT_NO_COPY, identity=hashed.identity, cause=cause,
                route=_text_route(vault, row), verified=True)
        _count(result, CORRUPT_NO_COPY)
    else:
        _repair(vault, row, hashed, cause, pace, result, reads)
    return True


def _confirm_damage(vault: Path, row: Row, hashed: _Hashed) -> bool | None:
    """Serialized with governed writes: whether the hashed file is unchanged and its binding still names the hash.

    False when the binding moved on, so a governed write explains the change. None when the guard
    is busy, the binding cannot be read, or the file changed again; the next pass decides then.
    The check writes nothing, so it takes the consistency guard, which claims no writer authority.
    """
    from .writer_lease import get_manager

    try:
        with get_manager().consistency_guard(vault, operation="original_fixity_check", holder_kind="background"):
            bound = _still_bound(vault, row)
            if not bound:
                return bound
            return True if _version(vault, row) == hashed.version else None
    except (OpError, _Absent, _Unreadable):
        return None


# --- restore -----------------------------------------------------------------------------------


class _Changed(Exception):
    """The file or its binding changed after the hash; nothing moves."""


def _copies(vault: Path, row: Row, reads: _Reads) -> list[dict[str, str]]:
    """The candidate copies that may hold the row's bytes, in the order a restore tries them (D5, D8).

    Local copies come first, because they need no download; the replicas that the binding lists follow, the store
    that serves eviction first. This reads no candidate: a restore hashes one before it uses it. A local candidate
    whose recorded size is not the row's cannot hold its bytes, so it is left out.
    """
    found: list[dict[str, str]] = []
    with closing(_connect(vault)) as connection:
        others = connection.execute(
            f"SELECT kind, path FROM originals WHERE sha256 = ? AND path != ? AND kind IN (?, ?)"
            f" AND state IN ({_marks(_PRESENT)}) AND (size IS NULL OR ? IS NULL OR size = ?) ORDER BY kind = ?, path",
            (row.sha256, row.path, BLOB, FILE, *_PRESENT, row.size, row.size, FILE)).fetchall()
    found.extend({"source": POOL_BLOB if kind == BLOB else STORED_ORIGINAL, "path": path} for kind, path in others)
    for outside, sha256, size_then in reads.recorded_files():
        if sha256 == row.sha256 and row.size in (None, size_then) and _outside_size(outside) == size_then:
            found.append({"source": LOCAL_IMPORT, "path": str(outside)})
    return [*found, *_replica_copies(vault, row)]


def _replica_copies(vault: Path, row: Row) -> list[dict[str, str]]:
    """The replicas that the row's binding lists: the pointer of the store that serves eviction, then the others."""
    if row.kind != FILE:
        return []
    try:
        snapshot = originals.original_state(vault, row.path)
    except (ValueError, reserved_paths.ReservedPathLeafError):
        return []
    if snapshot.binary_sha256 != row.sha256:
        return []
    found = [{"source": MEDIA_STORE, "path": row.path}] if snapshot.reference is not None else []
    found.extend({"source": REPLICA, "store": replica.store, "object": replica.object, "version": replica.version,
                  "key_version": replica.key_version} for replica in snapshot.replicas)
    return found


def _repair_replicas(
    vault: Path, row: Row,
) -> tuple[dict[tuple[str, str, str] | None, tuple[originals.StoredObject, bool]], int | None, str]:
    """Read the current binding and the damage records once before trying stored copies.

    None is the lookup key for the eviction pointer. All candidates must come from the binding that holds the
    row's digest. A binding with a different digest would make a good copy look damaged.
    """
    from . import media_replicas

    try:
        snapshot = originals.original_state(vault, row.path)
        if snapshot.binary_sha256 != row.sha256:
            raise _Changed
        versions: dict[tuple[str, str, str] | None, originals.StoredObject] = {
            (replica.store, replica.object, replica.version): replica for replica in snapshot.replicas
        }
        if snapshot.reference is not None:
            versions[None] = snapshot.reference
        damaged = media_replicas.damaged_among(vault, versions.values())
    except (ValueError, reserved_paths.ReservedPathLeafError, sqlite3.Error):
        return {}, None, _UNREADABLE
    return {key: (replica, (replica.store, replica.object, replica.version) in damaged)
            for key, replica in versions.items()}, snapshot.binary_size, "no_longer_listed"


def _replica_unusable(vault: Path, replica: originals.StoredObject) -> str | None:
    """Why a restore does not read this replica: a reason token, or None when it may."""
    from . import media_store

    try:
        return media_store.replica_unusable(vault, replica)
    except (ValueError, reserved_paths.ReservedPathLeafError, sqlite3.Error):
        return _UNREADABLE
    except media_store.MediaStoreError as error:
        return error.code


def _outside_size(path: Path) -> int | None:
    """The size of a plain file outside the vault, or None when it is gone or is not one."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return info.st_size if stat.S_ISREG(info.st_mode) else None


def _text_route(vault: Path, row: Row) -> list[dict[str, str]]:
    """Where a text original may still be: the store's own page in store mode, then each file it came from."""
    from . import adopt, adoption_plan
    from .vault_store import read as store_read

    route: list[dict[str, str]] = []
    try:
        stored = store_read.owned_bytes(vault, row.path)  # None outside store mode
        text = adopt.text_source_body(stored.decode("utf-8")) if stored is not None else None
    except (OSError, sqlite3.Error, ValueError, RuntimeError):  # RuntimeError: a store refusal; the route is advice
        text = None
    if text is not None and hashlib.sha256(text.encode("utf-8")).hexdigest() == row.sha256:
        route.append({"source": VAULT_STORE, "path": row.path})
    try:
        entries = adoption_plan.read_import_entries(vault, vault / row.path)
    except (sqlite3.Error, RuntimeError):
        entries = []
    route.extend({"source": IMPORT_AGAIN, "path": path}
                 for path in dict.fromkeys(str(entry.imported_from) for entry in entries))
    return route


def clear_staging(vault: Path) -> None:
    """Remove what a stopped process left: staged copies in private state, and restore temporaries in the vault.

    A restore notes each temporary's name before it writes one, so a name noted here may name no file.
    Only a name in the reserved publish namespace is removed, so a damaged note cannot name an original.
    A kept copy (`_KEPT_SUFFIX`) stays: a pass rehashes it, and drops it when its row no longer needs it.
    """
    from . import media_store

    folder = table_path(vault).parent
    for leftover in folder.glob("*.part") if folder.is_dir() else ():
        leftover.unlink(missing_ok=True)
    if not table_path(vault).is_file():
        return
    with closing(_connect(vault)) as connection:
        noted = _meta(connection).get("temporaries", [])
    gone = [entry for entry in noted
            if held_fs.is_publish_temporary(entry[1]) and media_store._remove_temporary(vault, *entry)]
    _note_temporaries(vault, [], gone)


def _note_temporaries(vault: Path, add: list[list[str]], drop: list[list[str]]) -> None:
    """Keep the list of restore temporaries: `[original path, temporary name]` pairs."""
    with closing(_connect(vault)) as connection, connection:
        noted = [entry for entry in _meta(connection).get("temporaries", []) if entry not in drop]
        _set_meta(connection, temporaries=[*noted, *(entry for entry in add if entry not in noted)])


@contextmanager
def _copy_parts(vault: Path, row: Row, copy: dict[str, str], offered: Identity | None) -> Iterator[Iterable[bytes]]:
    """The uncompressed bytes of a vault, journal or kept copy; `offered` is the identity that the pass saw of a kept one."""
    if copy["source"] == KEPT_COPY:
        assert offered is not None  # a kept copy is a candidate only when the pass saw one
        with _kept_stream(kept_path(vault, row.sha256), offered) as chunks:
            yield chunks
        return
    if copy["source"] == LOCAL_IMPORT:
        descriptor = os.open(copy["path"], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(descriptor, "rb") as stream:
            yield iter(lambda: stream.read(_CHUNK), b"")
        return
    copy_row = Row(copy["path"], "", BLOB if copy["source"] == POOL_BLOB else FILE, "", None, False, None,
                   UNVERIFIED, None, [], None)
    with _open(vault, copy_row) as source:
        yield _parts(copy_row, source.stream)


def _stage(vault: Path, row: Row, copy: dict[str, str], pace: _Pace, *,
           reference: originals.StoredObject | None = None, offered: Identity | None = None) -> Path | str:
    """Write one candidate into private state as the row's file bytes; keep it only if it hashes to the binding.

    A kept copy is hashed as it is copied (design D9), so no later change of it reaches the vault. Returns the staged
    file, or the token that says why the candidate did not verify.
    """
    from . import archive_members, media_replicas, media_store

    staged = private_state.store(vault, STORE_DIRNAME) / f"{secrets.token_hex(16)}.part"
    damage = None
    try:
        with open(staged, "xb") as sink:
            with archive_members.blob_writer(sink) if row.kind == BLOB else _plain(sink) as target:
                if reference is not None:
                    head = media_store.write_stored_original(
                        vault, reference, target, store=copy["store"] if copy["source"] == REPLICA else None, prove=True)
                    sha256, size = head.sha256, head.size
                else:
                    digest, size = hashlib.sha256(), 0
                    with _copy_parts(vault, row, copy, offered) as parts:
                        for chunk in pace.chunks(parts):
                            digest.update(chunk)
                            target.write(chunk)
                            size += len(chunk)
                    sha256 = digest.hexdigest()
            sink.flush()
            os.fsync(sink.fileno())
        if sha256 == row.sha256 and (row.size is None or size == row.size):
            return staged
        failure, damage = _HASH_MISMATCH, media_replicas.PLAINTEXT_MISMATCH
    except _Changed:
        staged.unlink(missing_ok=True)
        raise
    except (OSError, ValueError, reserved_paths.ReservedPathLeafError, media_store.MediaStoreError, _Unreadable,
            _KeptRefused, *_UNDECODABLE) as error:
        log.info("original fixity: a %s copy could not be read: %s", copy["source"], type(error).__name__)
        failure = (error.failure if isinstance(error, media_store.ReplicaAbsent)
                   else str(getattr(error, "code", None) or type(error).__name__))
        damage = media_store.replica_damage(error) if isinstance(error, media_store.MediaStoreError) else None
    staged.unlink(missing_ok=True)
    if reference is not None and damage is not None:
        _quarantine(vault, row, reference, damage)
    return failure


def _quarantine(vault: Path, row: Row, replica: originals.StoredObject, failure: str) -> None:
    """Record a missing or damaged source so a later repair skips it."""
    from . import media_replicas

    try:
        media_replicas.quarantine(vault, row.path, replica, level=media_replicas.DECRYPTED, failure=failure)
    except (sqlite3.Error, OSError):
        log.warning("original fixity: a damaged replica was not recorded", exc_info=True)


def kept_path(vault: Path, sha256: str) -> Path:
    """The one kept copy of a digest: written by a failed repair or by an operator's offer Job, read as untrusted."""
    return private_state.store(vault, STORE_DIRNAME) / f"{sha256}{_KEPT_SUFFIX}"


def _offers(vault: Path) -> dict[str, Identity]:
    """The kept copies in private state, by digest, each with the identity it has now.

    The stat does not follow a link, so a link reads as its own file and a read of it refuses it.
    """
    folder = table_path(vault).parent
    found: dict[str, Identity] = {}
    for kept in folder.glob(f"*{_KEPT_SUFFIX}") if folder.is_dir() else ():
        digest = kept.name.removesuffix(_KEPT_SUFFIX)
        if originals.is_sha256(digest):
            with suppress(OSError):
                found[digest] = Identity.of(kept.lstat())
    return found


def _token(identity: Identity) -> str:
    """A kept copy's file identity as the text that a route records and the sweep compares."""
    return json.dumps(identity.record(), sort_keys=True, separators=(",", ":"))


def _refused(row: Row, kept: Identity) -> bool:
    """Whether the row refused this very kept copy: a new offer is a new file, so it is tried again (design D5)."""
    return any(step.get("source") == KEPT_COPY and "refused" in step and step.get("kept") == _token(kept)
               for step in row.route)


def _offer(row: Row, reads: _Reads) -> Identity | None:
    """The kept copy that serves the row: its digest's, for a file or member, unless the row refused it."""
    kept = reads.offers().get(row.sha256)
    return kept if kept is not None and row.kind in (FILE, BLOB) and not _refused(row, kept) else None


def _refuse(vault: Path, row: Row, code: str, kept: Identity) -> None:
    """Keep the row unresolved and name the kept copy that it refuses, so no later pass stages that copy again."""
    route = [step for step in row.route if step.get("source") != KEPT_COPY]
    _record(vault, row, state=row.state, identity=row.identity, cause=row.cause,
            route=[*route, {"source": KEPT_COPY, "refused": code, "kept": _token(kept)}])


class _KeptRefused(Exception):
    """The kept copy is no regular file; `code` says why it is refused."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@contextmanager
def _kept_stream(path: Path, offered: Identity) -> Iterator[Iterator[bytes]]:
    """The kept copy as untrusted input (design D1): a regular file, opened without following a link.

    A file that is not the one the pass saw is a newer offer, which the next pass reads: `_Changed`, no refusal.
    """
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        raise _Changed from None
    except OSError:
        raise _KeptRefused(_UNREADABLE) from None
    if not stat.S_ISREG(before.st_mode):
        raise _KeptRefused(_NOT_REGULAR)
    if Identity.of(before) != offered:
        raise _Changed
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        raise _Changed from None
    except OSError as error:
        raise _KeptRefused(_NOT_REGULAR if error.errno == errno.ELOOP else _UNREADABLE) from None
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise _KeptRefused(_NOT_REGULAR)
        if Identity.of(info) != offered:
            raise _Changed

        def chunks() -> Iterator[bytes]:
            try:
                while chunk := stream.read(_CHUNK):
                    yield chunk
            except OSError:
                raise _KeptRefused(_UNREADABLE) from None

        yield chunks()


def _keep(vault: Path, row: Row, staged: Path) -> None:
    """Keep a verified copy that could not be put in place, so the next attempt downloads nothing."""
    try:
        os.replace(staged, kept_path(vault, row.sha256))
    except OSError:
        log.warning("original fixity: a verified copy could not be kept", exc_info=True)
        staged.unlink(missing_ok=True)


#: The kept digests that one lookup of `_KEPT_NEEDED` carries: far under SQLite's limit on bound values.
_KEPT_BATCH = 200
#: The kept digests that a row still needs, with the identity of each copy: at most one row for each digest asked
#: about, however many rows share it, because each digest is one probe of `originals_restorable` and not a scan of its
#: matches. A row that refused this copy (its route names the copy's identity) no longer needs it; the route is read
#: with SQLite's JSON functions.
_KEPT_NEEDED = ("WITH kept(sha256, token) AS (VALUES {values}) SELECT sha256 FROM kept WHERE EXISTS "
                f"(SELECT 1 FROM originals WHERE originals.{_RESTORABLE} AND originals.sha256 = kept.sha256 "
                f"AND originals.kind IN ('{FILE}', '{BLOB}') AND NOT EXISTS "
                f"(SELECT 1 FROM json_each(originals.route) AS step WHERE json_extract(step.value, '$.source') = "
                f"'{KEPT_COPY}' AND json_extract(step.value, '$.refused') IS NOT NULL "
                "AND json_extract(step.value, '$.kept') = kept.token))")


def _drop_unneeded_kept_copies(vault: Path, connection: sqlite3.Connection) -> None:
    """Remove each kept copy that no row still needs: the rows restored, changed their hash, retired or refused it.

    The table is asked about the kept digests only, a bounded batch at a time, never for every unresolved row. A copy
    goes by the identity it had when the sweep read it, so an offer that arrives meanwhile stays (design D9).
    """
    kept_copies = _offers(vault)
    digests = list(kept_copies)
    for start in range(0, len(digests), _KEPT_BATCH):  # almost every pass has none: the table is not queried at all
        batch = digests[start:start + _KEPT_BATCH]
        needed = {sha256 for (sha256,) in connection.execute(
            _KEPT_NEEDED.format(values=", ".join("(?, ?)" for _ in batch)),
            [value for sha256 in batch for value in (sha256, _token(kept_copies[sha256]))])}
        for sha256 in batch:
            if sha256 not in needed:
                kept = kept_path(vault, sha256)
                with suppress(OSError):
                    # The identity is read again here, just before the unlink. An offer that lands in the tiny window
                    # between this read and the unlink is lost, which costs one offer that runbook step 9 repeats.
                    if Identity.of(kept.lstat()) == kept_copies[sha256]:
                        kept.unlink(missing_ok=True)


@contextmanager
def _plain(sink: BinaryIO) -> Iterator[BinaryIO]:
    yield sink


def _repair(vault: Path, row: Row, hashed: _Hashed, cause: str, pace: _Pace, result: PassResult,
            reads: _Reads) -> None:
    """Restore a damaged original from the first copy that verifies, or record that none does."""
    copies = _copies(vault, row, reads)
    install = _install
    if row.kind == FILE and originals.pooled(vault, row.path) is not None:
        # The damaged bytes are the shared pool object, which the pool's owner replaces; the logical path keeps no file.
        # Another pooled filing of these bytes shares the damage, so it is no copy.
        copies = [copy for copy in copies if copy["source"] != STORED_ORIGINAL or originals.pooled(vault, copy["path"]) is None]
        install = _install_pooled
    kept = _kept_trash(vault, row, hashed)
    offered = _offer(row, reads)
    if offered is not None:
        copies = [{"source": KEPT_COPY}, *copies]  # verified by an earlier attempt or offered by an operator: no download
    if row.kind == FILE and install is _install and _hides_pool_object(vault, row, pace):
        # A good shared object needs no copy and no kept copy: the damaged file only moves to Trash (design D4).
        copies, install, offered = [{"source": SHARED_ORIGINAL}], _trash_over_pool_object, None
    # The replicas this pass named and did not restore from, with why: the route records them (D8).
    tried: list[dict[str, str]] = []
    replica_inputs = None
    damaged_digests: set[str] = set()
    for copy in copies:
        source = copy["source"]
        replica = source in (MEDIA_STORE, REPLICA)
        # A copy that cost a download, now or before. A member keeps no replicas, so its kept copy re-reads no binding.
        downloaded = replica or (source == KEPT_COPY and row.kind == FILE)
        try:
            reference = None
            expected = row
            if downloaded:
                if replica_inputs is None:
                    replica_inputs = _repair_replicas(vault, row)
                versions, bound_size, unreadable = replica_inputs
                if not replica and unreadable == _UNREADABLE:
                    result.rescheduled += 1  # Keep the download until the current binding can be read.
                    return
                expected = replace(row, size=bound_size)
            if replica:
                key = None if source == MEDIA_STORE else (copy["store"], copy["object"], copy["version"])
                if (entry := versions.get(key)) is None:
                    tried.append({**copy, "failed": unreadable})
                    continue
                reference, quarantined = entry
                if quarantined or reference.ciphertext_sha256 in damaged_digests:
                    tried.append({**copy, "failed": "quarantined"})
                    continue
                if (reason := _replica_unusable(vault, reference)) is not None:
                    tried.append({**copy, "failed": reason})
                    continue
            # The shared object is read in place: nothing is staged, and the install only moves the damaged file away.
            staged = None if source == SHARED_ORIGINAL else _stage(
                vault, expected, copy, pace, reference=reference, offered=offered if source == KEPT_COPY else None)
        except _Changed:
            result.rescheduled += 1  # The binding was rebound since the row was read: the next pass decides afresh.
            return
        if isinstance(staged, str):
            if reference is not None and staged == _HASH_MISMATCH:
                # This pass already proved that this ciphertext decrypts to the wrong bytes.
                damaged_digests.add(reference.ciphertext_sha256)
            if source == KEPT_COPY and staged in _KEPT_FAULTS:
                assert offered is not None  # a kept copy is a candidate only when the pass saw one
                tried.append({**copy, "refused": staged, "kept": _token(offered)})
            elif downloaded:
                tried.append({**copy, "failed": staged})
            continue
        trashed: list[str] = []
        keep = False
        try:
            install(vault, row, hashed, staged, cause, kept=kept, trashed=trashed)
        except _Changed:
            result.rescheduled += 1  # The next pass hashes the file again and decides afresh.
            return
        except (OSError, ValueError, held_fs.HeldFsError, reserved_paths.ReservedPathLeafError, OpError) as error:
            if isinstance(error, OpError) and (
                not downloaded or error.code != "MUTATION_BUSY" or error.details.get("committed") is not False
            ):
                result.rescheduled += 1
                return
            keep = replica  # A kept copy is already kept, and a copy staged from the vault costs no download.
            # The copy verified but could not be put in place. The row keeps its last identity and
            # verification time, so the next pass finds it changed or due, and tries again.
            code = getattr(error, "code", None) or type(error).__name__
            log.warning("original fixity: a restore failed: %s", code)
            # The entry names the Trash copy of these bytes, so a retry adds no second one.
            trash = trashed[0] if trashed else kept
            _record(vault, row, state=CORRUPT_NO_COPY, identity=row.identity, cause=cause,
                    route=[*tried, {**copy, "code": str(code),
                                    **({"trash": trash, "found_sha256": hashed.sha256} if trash else {})}])
            _count(result, CORRUPT_NO_COPY)
            return
        finally:
            if keep and staged is not None:
                _keep(vault, row, staged)
            elif staged is not None:
                staged.unlink(missing_ok=True)
        if (identity := _read_back(vault, row, pace)) is None:
            # Only an original that hashes to its binding is restored (design D5). A kept copy is not tried again.
            step = ({**copy, "refused": READ_BACK_FAILED, "kept": _token(offered)}
                    if source == KEPT_COPY and offered is not None else {**copy, "code": READ_BACK_FAILED})
            _record(vault, row, state=CORRUPT_NO_COPY, identity=row.identity, cause=cause, route=[*tried, step])
            _count(result, CORRUPT_NO_COPY)
            return
        _after_restore(vault, row)
        _record(vault, row, state=RESTORED, identity=identity, cause=cause, route=[*tried, copy], verified=True)
        _count(result, RESTORED)
        return
    _record(vault, row, state=CORRUPT_NO_COPY, identity=hashed.identity, cause=cause, route=tried, verified=True)
    _count(result, CORRUPT_NO_COPY)


def _read_back(vault: Path, row: Row, pace: _Pace) -> Identity | None:
    """The identity of the original read again through its filing, when its bytes hash to the binding (design D5)."""
    try:
        hashed = _hash(vault, row, pace)
    except (_Absent, _Unreadable):
        return None
    return hashed.identity if hashed.sha256 == row.sha256 else None


def _reading(vault: Path, row: Row) -> str | None:
    """Where the row's filing reads its bytes once its file is gone, or None when it names this original no longer.

    The answer is one of `originals.POOL_OBJECT`, `POOL_RETIRED` and `NO_POOL` (the filing's own path), by the rule of
    `originals.original_state` (design D2), factored as `originals.pool_reading` and asked as if the pool object
    existed. A restore adds `may_share_bytes`: a suffix-less filing keeps an ordinary file, never a pool-only one.
    A member blob is read at its own path. A companion retired to Trash is read nowhere, whatever the archive.
    """
    from .trash_metadata import retired_companion

    if row.kind == BLOB:
        return originals.NO_POOL
    try:
        found = originals.bound_companion(vault, row.path)
        binding = originals.binary_binding(found[1]) if found is not None else None
        if found is None or binding is None or binding.sha256 != row.sha256:
            return None
        companion, fields, data = found
        reads = (originals.pool_reading(vault, row.path, binding, companion, fields, data, once_published=True)
                 if originals.may_share_bytes(row.path) else originals.NO_POOL)
        if reads == originals.NO_POOL and retired_companion(vault, companion, fields, hashlib.sha256(data).hexdigest()):
            reads = originals.POOL_RETIRED
    except (ValueError, held_fs.HeldFsError, reserved_paths.ReservedPathLeafError):
        return None  # Unreadable now, or a retirement that Trash no longer confirms: the next pass asks again.
    return reads


def _hides_pool_object(vault: Path, row: Row, pace: _Pace) -> bool:
    """Whether a damaged file at the row's path hides a shared object that hashes to the binding (design D4).

    The filing reads that object once the file is gone. The object is read in full, since only its hash tells it
    from damage.
    """
    from . import original_pool

    if _reading(vault, row) != originals.POOL_OBJECT:
        return False
    digest = hashlib.sha256()
    try:
        with original_pool.open_object(vault, row.sha256, None) as shared:
            for chunk in pace.chunks(iter(lambda: shared.stream.read(_CHUNK), b"")):
                digest.update(chunk)
            shared.require_current()
    except (ValueError, OSError, held_fs.HeldFsError, reserved_paths.ReservedPathLeafError):
        return False
    return digest.hexdigest() == row.sha256


def _kept_trash(vault: Path, row: Row, hashed: _Hashed) -> str | None:
    """The Trash copy that an earlier failed replace of this row left of these same bytes, if it is still there."""
    if hashed.sha256 is None:
        return None  # Bytes that no longer decode have no hash to match an earlier Trash copy by.
    for entry in row.route:
        trash = entry.get("trash")
        if trash and entry.get("found_sha256") == hashed.sha256 and (vault / trash).is_file():
            return str(trash)
    return None


def _after_restore(vault: Path, row: Row) -> None:
    """A cached original records its new file identity, so the media store keeps trusting its copy."""
    from . import media_store

    if row.kind != FILE or not row.stored:
        return
    try:
        media_store.recover_cache(vault, vault / row.path, originals.original_state(vault, row.path))
    except Exception:  # noqa: BLE001 - the restore stands; an unrecorded cache costs only a later hash
        log.warning("original fixity: the media cache of a restored original was not recorded", exc_info=True)


def _install(vault: Path, row: Row, hashed: _Hashed, staged: Path, cause: str, *, kept: str | None,
             trashed: list[str]) -> None:
    """Put the verified bytes in place of the damaged original, and the changed bytes in Trash.

    Both copies are written beside the original, outside the vault guard, under names noted first so
    that a stopped process's are swept at the next start. Under the guard the file and its binding are
    checked again and the changed bytes move to Trash with their metadata. The file is checked once
    more, and the verified bytes replace it in one rename.
    The Trash move comes first, so a failed replace never loses the changed bytes. `kept` names the
    Trash copy that an earlier failed replace left of these same bytes, and then no second copy is made;
    `trashed` receives the vault path of a new Trash copy.
    """
    from . import media_store

    target = PurePosixPath(row.path)
    damaged_name, restored_name = held_fs.publish_temporary_name(), held_fs.publish_temporary_name()
    noted = [[row.path, damaged_name], [row.path, restored_name]]
    _note_temporaries(vault, noted, [])
    written: dict[str, held_fs.StableIdentity] = {}
    try:
        with held_fs.acquire(vault).require() as filesystem, \
                filesystem.parent(target.parent.as_posix(), access="mutate").require() as parent:

            def unchanged() -> None:
                with filesystem.file(parent, target.name).require() as current:
                    if current.version() != hashed.version:
                        raise _Changed

            try:
                if kept is None:
                    with filesystem.file(parent, target.name).require() as damaged:
                        if damaged.version() != hashed.version:
                            raise _Changed
                        filesystem.copy(damaged, parent, damaged_name).require()
                        written[damaged_name] = _identity_of(filesystem, parent, damaged_name)
                        if damaged.version() != hashed.version:
                            raise _Changed
                with filesystem.file(parent, restored_name, access="write", create=True,
                                     exclusive=True).require() as fresh:
                    written[restored_name] = fresh.identity  # known before the write, so a failed one is removed
                    filesystem.write(fresh, held_fs.Chunks(open=lambda: _file_parts(staged))).require()
                    written[restored_name] = fresh.identity
                with media_store._guard(vault, "original_fixity_restore"):
                    if not _still_bound(vault, row):
                        raise _Changed
                    unchanged()
                    if kept is None:
                        trashed.append(_trash_changed(vault, filesystem, parent, damaged_name, written, row, hashed,
                                                      cause))
                    unchanged()  # A write outside Evermatter since the first check keeps its bytes.
                    _rename(filesystem, parent, restored_name, written, parent, target.name, replace=True)
                    filesystem.flush_directory(parent).require()
            finally:
                for name, identity in written.items():
                    with suppress(held_fs.HeldFsError, OSError):
                        leftover = filesystem.file(parent, name, access="mutate")
                        if leftover.ok:
                            with leftover.require() as residue:
                                if residue.identity == identity:
                                    filesystem.unlink(residue).require()
    finally:
        _note_temporaries(vault, [], noted)


def _install_pooled(vault: Path, row: Row, hashed: _Hashed, staged: Path, cause: str, *, kept: str | None,
                    trashed: list[str]) -> None:
    """Put the verified bytes in place of a damaged shared pool object, and the changed bytes in Trash.

    As in `_install`, the changed bytes are copied beside the filing's companion under a noted name, read through
    the filing's binding. The pool's owner stages the verified bytes inside the pool, outside the vault guard.
    Under the guard the binding and the object are checked again, the changed bytes move to Trash, and the owner
    replaces that exact object version.
    """
    from . import media_store, original_pool

    shared = originals.pooled(vault, row.path)
    if shared is None or shared.binary_size is None:
        raise _Changed
    target = PurePosixPath(row.path)
    damaged_name = held_fs.publish_temporary_name()
    noted = [[row.path, damaged_name]]
    _note_temporaries(vault, noted, [])
    written: dict[str, held_fs.StableIdentity] = {}
    try:
        with held_fs.acquire(vault).require() as filesystem, \
                filesystem.parent(target.parent.as_posix(), access="mutate").require() as parent:
            try:
                if kept is None:
                    with _held(vault, row) as damaged, filesystem.file(parent, damaged_name, access="write",
                                                                        create=True, exclusive=True).require() as copy:
                        written[damaged_name] = copy.identity  # known before the write, so a failed one is removed
                        if damaged.version != hashed.version:
                            raise _Changed
                        filesystem.write(copy, held_fs.Chunks(open=lambda: _stream_parts(damaged.stream))).require()
                        damaged.require_current()
                with original_pool.prepare(vault, row.sha256, shared.binary_size,
                                           held_fs.Chunks(open=lambda: _file_parts(staged)), replacing=True) as fresh:
                    with media_store._guard(vault, "original_fixity_restore"):
                        if not _still_bound(vault, row) or _version(vault, row) != hashed.version:
                            raise _Changed
                        if kept is None:
                            trashed.append(_trash_changed(vault, filesystem, parent, damaged_name, written, row,
                                                          hashed, cause))
                        fresh.replace(hashed.version)
            except (_Absent, _Unreadable, original_pool.PublicationRace):
                raise _Changed from None  # The object changed or went since the hash; the next pass decides.
            finally:
                for name, identity in written.items():
                    with suppress(held_fs.HeldFsError, OSError):
                        leftover = filesystem.file(parent, name, access="mutate")
                        if leftover.ok:
                            with leftover.require() as residue:
                                if residue.identity == identity:
                                    filesystem.unlink(residue).require()
    finally:
        _note_temporaries(vault, [], noted)


def _trash_over_pool_object(vault: Path, row: Row, hashed: _Hashed, staged: None, cause: str, *, kept: str | None,
                            trashed: list[str]) -> None:
    """Move a damaged file to Trash, so that its filing reads the good shared object; nothing is written (design D4).

    The binding and the file are checked again under the vault guard. The file itself moves, by its identity, so a
    write that lands after the check is in Trash with the rest. `kept` names the Trash copy that an earlier failed
    replace left of these same bytes, and then no second copy is made: the file is only removed.
    """
    from . import media_store

    target = PurePosixPath(row.path)
    with held_fs.acquire(vault).require() as filesystem, \
            filesystem.parent(target.parent.as_posix(), access="mutate").require() as parent:
        with media_store._guard(vault, "original_fixity_restore"):
            if not _still_bound(vault, row):
                raise _Changed
            with filesystem.file(parent, target.name, access="mutate").require() as damaged:
                if damaged.version() != hashed.version:
                    raise _Changed
                written = {target.name: damaged.identity}
                if kept is not None:
                    # An earlier failed replace already put these bytes in Trash: the file only goes, as `_install` does.
                    filesystem.unlink(damaged).require()
                    filesystem.flush_directory(parent).require()
                    return
            trashed.append(_trash_changed(vault, filesystem, parent, target.name, written, row, hashed, cause))


def _place_at_path(vault: Path, row: Row, staged: Path) -> None:
    """Put the verified bytes at the missing original's own path, where nothing is, in one no-replace rename (design D3).

    The bytes are written beside the path under a noted name, outside the vault guard. Under the guard the binding is
    checked again, and the rename refuses a path that holds a file: the owner may have reused it, and what sits
    there is kept.
    """
    from . import media_store

    target = PurePosixPath(row.path)
    name = held_fs.publish_temporary_name()
    noted = [[row.path, name]]
    _note_temporaries(vault, noted, [])
    written: dict[str, held_fs.StableIdentity] = {}
    try:
        with held_fs.acquire(vault).require() as filesystem, \
                filesystem.parent(target.parent.as_posix(), access="mutate", create=True).require() as parent:
            try:
                with filesystem.file(parent, name, access="write", create=True, exclusive=True).require() as fresh:
                    written[name] = fresh.identity  # known before the write, so a failed one is removed
                    filesystem.write(fresh, held_fs.Chunks(open=lambda: _file_parts(staged))).require()
                with media_store._guard(vault, "original_fixity_restore"):
                    if not _still_bound(vault, row):
                        raise _Changed
                    try:
                        _rename(filesystem, parent, name, written, parent, target.name)
                    except held_fs.HeldFsError as error:
                        if error.code == "DESTINATION_EXISTS":
                            raise _Changed from None
                        raise
                    filesystem.flush_directory(parent).require()
            finally:
                for leftover_name, identity in written.items():
                    with suppress(held_fs.HeldFsError, OSError):
                        leftover = filesystem.file(parent, leftover_name, access="mutate")
                        if leftover.ok:
                            with leftover.require() as residue:
                                if residue.identity == identity:
                                    filesystem.unlink(residue).require()
    finally:
        _note_temporaries(vault, [], noted)


def _file_at(vault: Path, relative: str) -> bool:
    """Whether anything sits at the vault path now, links included; a vault guard holder asks it."""
    try:
        os.lstat(vault / relative)
    except FileNotFoundError:
        return False
    return True


def _publish_pool_object(vault: Path, row: Row, staged: Path) -> None:
    """Publish the verified bytes as the shared pool object, so every filing of the digest reads it again (design D2).

    The pool's owner stages the bytes inside the pool, outside the vault guard, and publishes them under it. An
    object that another writer published first is hashed and kept, as the media store's own hydration does.
    """
    from . import media_store, original_pool

    try:
        # The staged bytes hash to the binding, so their size is the object's.
        with original_pool.prepare(vault, row.sha256, staged.stat().st_size,
                                   held_fs.Chunks(open=lambda: _file_parts(staged))) as prepared:
            for _attempt in range(3):
                try:
                    with media_store._guard(vault, "original_fixity_restore"):
                        if not _still_bound(vault, row) or _file_at(vault, row.path):
                            raise _Changed  # A file at the path would hide the object, and fixity replaces none.
                        prepared.publish()
                        return
                except original_pool.PublicationRace:
                    prepared.confirm_existing()  # Hash the object that won, outside the guard.
            raise _Changed  # The pool stayed busy: the next pass decides afresh.
    except original_pool.ObjectMismatch:
        raise _Changed from None  # An object of other bytes is there now: a damaged one, which a repair owns.


def _trash_changed(vault: Path, filesystem, parent, damaged_name: str, written: dict[str, held_fs.StableIdentity],
                   row: Row, hashed: _Hashed, cause: str) -> str:
    """Under the vault guard, move the changed bytes' copy to Trash with its metadata; returns its vault path."""
    from .delete_file import free_trash_path, planned_trash_path

    now = dt.datetime.now()
    planned = Path(planned_trash_path(vault, row.path, now))
    with filesystem.parent(planned.parent.as_posix(), create=True, access="mutate").require() as folder:
        leaf = free_trash_path(planned, lambda slot: _exists(filesystem, folder, slot.name)).name
        metadata = {
            "original_path": row.path, "trashed_at": now.isoformat(), "deleted_by": "evermatter",
            "reason": "original_fixity", "cause": cause,
            "expected_sha256": row.sha256, "found_sha256": hashed.sha256,
        }
        held_fs.publish_bytes(filesystem, folder, leaf + trash_metadata.METADATA_SUFFIX,
                              json.dumps(metadata, indent=2).encode("utf-8")).require()
        _rename(filesystem, parent, damaged_name, written, folder, leaf)
        filesystem.flush_directory(folder).require()
    return (planned.parent / leaf).as_posix()


def _stream_parts(stream: BinaryIO) -> Iterator[bytes]:
    stream.seek(0)
    return iter(lambda: stream.read(_CHUNK), b"")


def _identity_of(filesystem, parent, name: str) -> held_fs.StableIdentity:
    with filesystem.file(parent, name).require() as file:
        return file.identity


def _file_parts(path: Path) -> Iterator[bytes]:
    with open(path, "rb") as stream:
        yield from iter(lambda: stream.read(_CHUNK), b"")


def _rename(filesystem, parent, name: str, written: dict[str, held_fs.StableIdentity], destination, leaf: str, *,
            replace: bool = False) -> None:
    with filesystem.file(parent, name, access="mutate").require() as file:
        if file.identity != written[name]:
            raise _Changed
        filesystem.rename(file, destination, leaf, replace=replace).require()
    del written[name]


def _exists(filesystem, folder, name: str) -> bool:
    found = filesystem.file(folder, name)
    if found.ok:
        found.require().close()
    return found.ok


# --- what the owner and the operator see -------------------------------------------------------


def _when(value: float | None) -> str | None:
    return dt.datetime.fromtimestamp(value, dt.UTC).isoformat() if value else None


def _stale(meta: dict[str, Any]) -> bool:
    """Whether the last finished pass is older than three pass intervals: a stopped thread's count is no answer."""
    return time.time() - float(meta["pass_at"]) > 3 * pass_seconds()


def _no_answer(meta: dict[str, Any]) -> dict[str, object] | None:
    """Why the table's counts are no answer, or None when they are one.

    Counts answer only after a pass and a walk, while neither is stale: a table that no walk filled
    holds no originals to count. A walk is stale after two walk intervals. A failed walk is named.
    """
    failure = {"walk_error": meta["walk_error"]} if meta.get("walk_error") else {}
    if "pass_at" not in meta or "walk_at" not in meta:
        return {"state": SIGNAL_UNKNOWN, **failure}
    if _stale(meta):
        return {"state": SIGNAL_UNKNOWN, "last_pass_at": _when(meta["pass_at"]), **failure}
    if time.time() - float(meta["walk_at"]) > 2 * walk_seconds():
        return {"state": SIGNAL_UNKNOWN, "last_walk_at": _when(meta["walk_at"]), **failure}
    return None


def _pass_partial(meta: dict[str, Any], unverified: int) -> bool:
    # A large archive takes many passes to read, and until then nobody knows what an unread original holds.
    # An interrupted pass or an original that it could not decide leaves some row states unverified. A record of an
    # earlier release has no `undecided`, so its rescheduled originals count as undecided until the next pass.
    undecided = meta.get("undecided", (meta.get("unreadable") or 0) + (meta.get("rescheduled") or 0))
    return meta.get("pass_started_at", 0) > meta["pass_at"] or bool(undecided) or bool(unverified)


def readiness(vault: Path | None) -> dict[str, object]:
    """The content-free readiness block: the count of unresolved originals, `unknown`, or `off`.

    `unknown` holds until a pass and a walk have finished and while either is stale; it then carries the stale
    time and any walk failure code. It carries no path, name or hash, and never makes a cell unready (D9).
    """
    if disabled():
        return {"state": SIGNAL_OFF}
    try:
        connection = _reader(Path(vault)) if vault is not None else None
        if connection is None:
            return {"state": SIGNAL_UNKNOWN}
        with closing(connection):
            meta = _meta(connection)
    except (sqlite3.Error, OSError, ValueError):
        return {"state": SIGNAL_UNKNOWN}
    unknown = _no_answer(meta)
    if unknown is not None:
        return unknown
    if not isinstance(meta.get("unresolved"), int):
        return {"state": SIGNAL_UNKNOWN}
    return {"state": SIGNAL_MEASURED, "unresolved": meta["unresolved"]}


def status(vault: Path | None) -> dict[str, object]:
    """The `originals` block of `evermatter status`: counts by state, or `unknown` before the first pass.

    An unfinished pass or a pass that left an original undecided marks the counts partial.
    A stale last pass reads `unknown` with its time. An unknown count is never zero.
    """
    if disabled():
        return {"state": SIGNAL_OFF}
    try:
        connection = _reader(Path(vault)) if vault is not None else None
        if connection is None:
            return {"state": SIGNAL_UNKNOWN}
        with closing(connection):
            meta = _meta(connection)
            counts = dict(connection.execute("SELECT state, COUNT(*) FROM originals GROUP BY state").fetchall())
            oldest = connection.execute(
                "SELECT MIN(verified_at) FROM originals WHERE state = ?", (VERIFIED,)).fetchone()[0]
    except (sqlite3.Error, OSError, ValueError):
        return {"state": SIGNAL_UNKNOWN, "code": "ORIGINAL_FIXITY_UNREADABLE"}
    unknown = _no_answer(meta)
    if unknown is not None:
        return unknown
    return {
        "state": SIGNAL_MEASURED,
        "coverage": "partial" if _pass_partial(meta, counts.get(UNVERIFIED, 0)) else "complete",
        "counts": {state: counts.get(state, 0) for state in _STATES},
        "last_pass_at": _when(meta["pass_at"]),
        "last_pass_unreadable": meta.get("unreadable"),
        "last_pass_rescheduled": meta.get("rescheduled"),
        "last_walk_at": _when(meta.get("walk_at")),
        "last_walk_error": meta.get("walk_error"),
        "oldest_verification_at": _when(oldest),
    }


def _fix(state: str) -> str:
    """What the owner does about a reported original, computed now so the cycle it names is the configured one."""
    if state == RESTORED:
        return ("Nothing to do: the original was restored from the copy in the route, and any changed bytes are "
                "in Trash. This item clears when the check verifies the original again, which takes up to one "
                f"verification cycle ({cycle_seconds() / 86400:g} days).")
    if state == MISSING:
        return ("Each route entry other than kept_copy is a candidate copy that Evermatter has not read. Check a "
                "candidate's SHA-256 and copy it back to the path, or restore the file from a backup. On Evermatter "
                "Cloud, ask support to restore it from a backup. Evermatter restores a missing original only from a "
                "kept copy, because the deletion may be deliberate. A kept copy, from support's offer or a failed "
                "repair, restores it on the next check. A kept_copy entry marked refused names a copy that the check "
                "will not use again until a new offer. One marked failed names a copy that the check could not read "
                "into place, for example for want of space; one with a code names a copy that verified but could not "
                "be written into place, for example while the vault was busy. The next check tries either again.")
    return ("Restore the file from a backup, or copy a candidate from the route after checking its SHA-256. "
            "On Evermatter Cloud, ask support to restore it from a backup. "
            "A replica entry names an encrypted object in a store: decrypt it with the identity of its key version. "
            "An entry marked failed says why fixity did not restore from it; owner_restores means its store is not "
            "immediate, so the owner retrieves it, and quarantined means a check found its bytes damaged. An entry "
            "with a code verified but could not be put in place, and the next pass tries it again from a copy that "
            "it keeps (kept_copy), so it downloads nothing twice. A kept copy, from support's offer or a failed "
            "repair, restores the original on the next check; a kept_copy entry marked refused names an offered "
            "copy that the check will not use again until a new offer. "
            "A vault_store entry is the store's own page: settle the held item with keep-store. "
            "The original is as Evermatter found it.")


def attention_findings(vault: Path) -> tuple[list[Any], str | None]:
    """One finding for each restored, missing or damaged original; read-only.

    Returns the findings and None when the last pass and walk give complete coverage. An unfinished pass
    or a pass that left an original undecided gives "partial". Coverage is "unknown" when
    fixity is off, before the first pass and walk finish, when either is stale, or when the table cannot
    be read; the findings recorded so far still come back.
    """
    from .audit import AuditFinding
    from .governance import egress

    if disabled():
        return [], "unknown"
    try:
        connection = _reader(Path(vault))
        if connection is None:
            return [], "unknown"
        with closing(connection):
            connection.execute("BEGIN")  # The coverage and findings must describe the same table snapshot.
            meta = _meta(connection)
            [unverified] = connection.execute("SELECT COUNT(*) FROM originals WHERE state = ?", (UNVERIFIED,)).fetchone()
            rows = [Row.of(values) for values in connection.execute(
                f"SELECT {_ROW_COLUMNS} FROM originals WHERE state IN ({_marks(REPORTED)}) ORDER BY path", REPORTED)]
    except (sqlite3.Error, OSError, ValueError):
        return [], "unknown"
    coverage = None
    if _no_answer(meta) is not None or meta.get("walk_error"):
        coverage = "unknown"
    elif _pass_partial(meta, unverified):
        coverage = "partial"
    # An outside path names the owner's own filesystem; another audience receives only the kind of copy.
    restricted = bool(rows) and egress.caller_restricted(Path(vault))

    def route(row: Row) -> list[dict[str, str]]:
        # A replica's store, key version, object and version locate ciphertext in the owner's store: owner only.
        return [copy if copy["source"] in _VAULT_COPIES or not restricted
                else {key: value for key, value in copy.items()
                      if key not in ("path", "store", "key_version", "object", "version", "kept")}
                for copy in row.route]

    return [
        AuditFinding(
            category="original_fixity",
            severity="info" if row.state == RESTORED else "error",
            path=row.binding,
            # Every vault file the finding names, so an audience that may not see one of them never receives it.
            paths=list(dict.fromkeys(
                [row.path, *(copy["path"] for copy in row.route if copy["source"] in _VAULT_COPIES)])),
            detail=f"stored original {row.path} is {row.state}" + (f" ({row.cause})" if row.cause else ""),
            proposed_fix=_fix(row.state),
            meta={"original_path": row.path, "kind": row.kind, "state": row.state, "cause": row.cause,
                  "expected_sha256": row.sha256, "route": route(row)},
        )
        for row in rows
    ], coverage


# --- the thread --------------------------------------------------------------------------------

_LOCK = threading.Lock()
_stop = foreground_priority.StopEvent()
_thread: threading.Thread | None = None


def start(vault_root: Path) -> threading.Thread | None:
    """Start the fixity daemon. Idempotent: a second call returns the live one."""
    global _thread
    if disabled():
        log.info("original fixity disabled by EVERMATTER_DISABLE_ORIGINAL_FIXITY")
        return None
    with _LOCK:
        if _thread is not None and _thread.is_alive():
            if _stop.is_set():
                raise RuntimeError("original fixity is stopping")
            return _thread
        _stop.clear()
        thread = threading.Thread(target=owner_local_thread(_run), args=(Path(vault_root).resolve(),),
                                  name="exomem-original-fixity",
                                  daemon=True)
        _thread = thread
        thread.start()
        return thread


def stop(timeout: float = 2.0, *, worker: threading.Thread | None = None) -> None:
    """Stop the daemon and wait briefly; a pass stops at its next chunk."""
    global _thread
    with _LOCK:
        thread = _thread
        if worker is not None and thread is not worker:
            return
        _stop.set()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=timeout)
    with _LOCK:
        if _thread is thread and (thread is None or not thread.is_alive()):
            _thread = None


def _run(vault: Path) -> None:
    try:
        clear_staging(vault)
    except Exception:  # noqa: BLE001 - a leftover temporary costs disk space, never a verification
        log.warning("original fixity: leftover staged copies stayed", exc_info=True)
    from . import serving_vault

    walked_at: float | None = None
    while not _stop.is_set():
        if serving_vault.read_only(vault):
            # A pass may restore an original into the vault, so a read-only vault defers every pass until a
            # process without the mode runs it (name-the-serving-vault D12).
            _stop.wait(pass_seconds())
            continue
        try:
            with foreground_priority.bulk(stop=_stop):
                if walked_at is None or time.time() - walked_at >= walk_seconds():
                    try:
                        walk(vault)
                        walked_at = time.time()
                    except Exception:  # noqa: BLE001 - a failed walk keeps the table it has; the pass still runs
                        log.warning("original fixity walk failed; it runs again at the next interval", exc_info=True)
                run_pass(vault)
        except foreground_priority.BulkCancelled:
            return
        except Exception:  # noqa: BLE001 - a failed pass must not end verification or deny the service
            log.warning("original fixity pass failed; it runs again at the next interval", exc_info=True)
        _stop.wait(pass_seconds())
