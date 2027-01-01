"""Rebuildable physical binding facts in the existing media ledger.

Canonical companions remain authoritative. An incomplete projection can never
authorize eviction or an automatic policy copy.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import Future
from contextlib import ExitStack, closing, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from itertools import islice
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from . import (
    foreground_priority,
    held_fs,
    media_capacity,
    media_version_counts,
    original_pool,
    originals,
    reserved_paths,
    trash_metadata,
    unicode_forms,
)
from .collection_store import connection as store_connection
from .media_version_counts import Figure

if TYPE_CHECKING:
    from .vault_store.read import StoreSnapshot

# These keys and the schema fields below belong to the versioned derived ledger.
_STATE = "physical-bindings-v1"
# Separate keys keep the checkpoint's format, which older code parses strictly and resets on an unknown field.
_SIDE = "physical-bindings-side-v1"
_IDENTITY = "physical-bindings-identity-v1"
# The rule that built the rows, part of the policy key: a new value makes an existing projection rebuild once. v1 let a
# page that names no stored copy leave the total known, v2 leaves out a broken page that can name no original.
_RULE = "names-reference-v2"
_FAILED = "physical-bindings-failed-v1"
# The running owner total with the exact checkpoint and side generation that produced it (design D1).
_TOTAL = "physical-bindings-total-v1"
# The one staging slot a store-mode rebuild claims while it fills and publishes a staged swap (design D6).
_BUILD = "physical-bindings-build-v1"
# A follow that lags at one audit row: where, since when, how many passes, and what the last pass could not read.
_STALLED = "physical-bindings-stalled-v1"
#: What a follow names when the media ledger refuses its publication, in place of a note or file (D7).
MEDIA_LEDGER = "the media ledger"
#: What a follow names when a read fails with no file of its own and no page being read, such as a store snapshot error.
VAULT_STORE = "the vault store"
_LOST_BINDING = "an extant companion lost its original binding"
_TOO_DEEP = "the page's front matter is nested too deeply to read"
_POLICY_PAGE = 256
_BINDING_COLUMNS = "binary_rel, companion_rel, companion_hash, object_key, sha256, size, resident_only, reference"
_CACHE_WITNESSES = "media_cache_witnesses"
_WITNESS_COLUMNS = "binary_rel, reference, sha256"
_WITNESS_JOURNAL = "media_cache_witness_journal"
_SIDE_COLUMNS = ("companion_rel, counted, flagged, displaced, object, version, sha256, size, reference, "
                 "binary_rel, owned, reason, names_reference")
#: The most audit rows that an offload checks read-only once it holds the boundary (D2).
REPLAY_ROWS = 256
#: Keep each guarded write small even when the edited versions occupy different index pages (D2).
PUBLISH_ROWS = 32
#: Upload admission applies at most this audit suffix in memory; past it the upload is answered busy (D5).
UPLOAD_SUFFIX_ROWS = 1_536
#: Bound the background offload's pre-hold follow to 2,048 audit rows (D2).
FOLLOW_ROUNDS = 2_048 // PUBLISH_ROWS
#: Offload follows to within one publication batch before each hold, so that saves landing between that follow and
#: the hold have the rest of the hold's REPLAY_ROWS as headroom.
HOLD_FOLLOW_ROWS = PUBLISH_ROWS
#: A follow that lags at one audit row for this many passes and STALL_SECONDS is stuck, not racing: it names its
#: cause and makes the owner total unknown. Three passes need more than the save that met the race and one retry.
STALL_PASSES = 3
#: Ten minutes: longer than a projector pass that owes a Trash rename and the queue's first backoff steps, so a race
#: that settles on its own never stands as a failure.
STALL_SECONDS = 600.0
#: Names this process in a failed rebuild's record, so a record that an earlier process wrote is retried once.
_PROCESS = uuid.uuid4().hex
log = logging.getLogger(__name__)

# The race and read-failure classes (design D3): a rebuild that meets one fails as a whole, and a follow lags.
# A deterministic fault of one page raises `ValueError` or `UnicodeError` instead. `PlacementChanged` is a
# `ValueError`, so a handler tests this tuple first. `RecursionError` here is a configuration or placement nested too
# deep; `classify` takes one from the page's own front matter as that page's fault.
RACES = (
    OSError, sqlite3.Error, held_fs.HeldFsError, RecursionError, store_connection.CollectionStoreError,
    store_connection.CollectionStoreUnavailable, reserved_paths.ReservedPathLeafError, trash_metadata.PlacementChanged,
)
# The closed outcomes of one follow round (`Followed.state`) and the kinds of `current`.
HEAD, ADVANCED, LAGGING, RACED, REBUILD = "head", "advanced", "lagging", "raced", "rebuild"
EVICTION, ALLOWANCE, CURSOR, CANDIDATES = "eviction", "allowance", "cursor", "candidates"


@dataclass(frozen=True, slots=True)
class Binding:
    binary_rel: str
    companion_rel: str
    companion_hash: str
    object_key: str
    sha256: str
    size: int
    resident_only: bool
    reference: str | None
    policy_refs: str | None = None


@dataclass(frozen=True, slots=True)
class PolicyFiling:
    binary_rel: str
    companion_rel: str
    companion_hash: str
    object_key: str
    sha256: str
    size: int
    resident_only: bool
    references: tuple[originals.StoredObject, ...]


@dataclass(frozen=True, slots=True)
class Checkpoint:
    generation: int = 0
    complete: bool = False
    revision: int | None = None
    seq: int | None = None
    policy: str | None = None
    policy_projection: bool = False


@dataclass(slots=True)
class DrainSnapshot:
    """Keep a published census and its temporary coverage tables on the drain's connection."""

    connection: sqlite3.Connection
    checkpoint: Checkpoint | None = None
    unresolved: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SideRow:
    """What the census's rule says of one page when its binding rows cannot hold it (design D3).

    A counted row names a version that the census counts: a confirmed displaced page, or a page whose
    binding `from_page` does not derive. An unknown row makes the owner total unknown and names the page;
    `flagged` is set exactly where the rebuild before the side table raised on the page, and stops eviction.
    `owned` is false for a page that the store does not own, which the store sweep checks.
    """

    companion_rel: str
    counted: bool
    flagged: bool = False
    displaced: bool = False
    object: str | None = None
    version: str | None = None
    sha256: str | None = None
    size: int | None = None
    reference: str | None = None
    binary_rel: str | None = None
    owned: bool = True
    reason: str | None = None
    #: Whether the page carries a stored copy reference (`stored_object`). An unknown row of a page that
    #: names none leaves the owner total known: it counts no stored version, as before the projection. It
    #: still stops eviction and the inventory while flagged. A page whose front matter does not parse counts as naming
    #: one, unless its text shows that it can name none (`originals.refused_header_names_none`): that page gets no row.
    names_reference: bool = True


@dataclass(frozen=True, slots=True)
class AuditRow:
    """The audit position and the backing SQLite file it came from."""

    seq: int
    revision: int | None = None
    at: str | None = None
    path: str | None = None
    device: int | None = None
    inode: int | None = None


def _audit_row_record(value: object) -> AuditRow | None:
    """The `AuditRow` that a meta record holds, or None when it holds none."""
    if not isinstance(value, dict):
        return None
    # Earlier builds of this unreleased change also recorded the store's schema cookie; the identity ignores it.
    try:
        return AuditRow(**{name: item for name, item in value.items() if name != "schema_cookie"})
    except TypeError:
        return None


@dataclass(frozen=True, slots=True)
class FailedRebuild:
    """A rebuild that failed as a whole: the generation it left, up to five notes or files, and its process."""

    generation: int
    blockers: tuple[tuple[str, str], ...]
    process: str


@dataclass(frozen=True, slots=True)
class Followed:
    """What one follow round did: `state` is one of HEAD, ADVANCED, LAGGING, RACED and REBUILD.

    ``stalled`` names up to five notes or files, or MEDIA_LEDGER, with their reasons, when a LAGGING round finds the
    follow stuck at the same audit row for STALL_PASSES passes and STALL_SECONDS (`stalled_follow`).
    """

    state: str
    reached: int | None = None
    lag: int | None = None
    reason: str | None = None
    stalled: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Basis:
    pooled: bool
    bounds: media_capacity.Bounds | None
    store: str | None
    policy_projection: bool = False


@dataclass(frozen=True, slots=True)
class ObjectFacts:
    object_key: str
    sha256: str
    size: int
    bindings: int
    resident_only: bool
    recoverable: bool
    owner_read: float | None
    pinned: bool
    references: tuple[originals.StoredObject, ...]
    #: One filing that holds each reference, in the same order: the first by path.
    owners: tuple[str, ...]
    checkpoint: Checkpoint


def basis(vault: Path) -> Basis:
    config = originals.configuration(vault)
    return Basis(original_pool.enabled(vault),
                 media_capacity.bounds_for(config, vault) if config is not None else None,
                 None if config is None else str(config["store"]), _policy_enabled(config))


def _policy_enabled(config: dict[str, object] | None) -> bool:
    from .media_protection import POLICY_FIELD

    return config is not None and POLICY_FIELD in config


def _tracks_bindings(vault: Path, ledger) -> bool:
    if original_pool.enabled(vault):
        return True
    try:
        config = originals.configuration(vault)
        if _policy_enabled(config):
            return True
        if config is not None and counts_allowance(vault, config):
            return True  # the owner total reads the projection in store mode (count-media-allowance-from-bindings D4)
        # A file write while protection is off must invalidate a prior protected frontier.
        with closing(ledger._connect(readonly=True)) as conn:
            state = checkpoint(conn)
            return state.complete and state.policy_projection
    except sqlite3.OperationalError:
        return True  # A busy or locked ledger may still hold a complete frontier, so withdraw it.
    except sqlite3.DatabaseError:
        # No reader, eviction included, can trust a corrupt ledger, so it must not refuse the file write.
        return False
    except (OSError, ValueError, RecursionError):
        # A temporary configuration failure must withdraw any old proof without refusing the file write.
        return True


def counts_allowance(vault: Path, config: dict[str, object]) -> bool:
    """Whether the owner total comes from this projection: a store-mode vault with an allowance (D1, D4)."""
    from .media_allowance import configured
    from .vault_store import mode

    return configured(config.get("allowance_bytes")) is not None and mode.store_mode_for_reads(vault)


def _create_witness_table(conn: sqlite3.Connection, table: str, *, rowid: bool = False) -> None:
    conn.execute(f"CREATE TABLE IF NOT EXISTS {table} ("
                 "binary_rel TEXT NOT NULL, reference TEXT NOT NULL, sha256 TEXT NOT NULL, "
                 f"PRIMARY KEY ({_WITNESS_COLUMNS}))" + ("" if rowid else " WITHOUT ROWID"))


def _create_projection_tables(conn: sqlite3.Connection, *, table: str = "", index: str = "") -> None:
    """Create the bindings, side row and policy filing tables with their indexes, in the one shape that both the
    live tables and a rebuild's staged twins take (D6). Each table name ends in ``table``, and each index name puts
    ``index`` after its table's base name: the live tables take neither suffix.
    """
    conn.execute(f"CREATE TABLE IF NOT EXISTS media_bindings{table} ("
                 "binary_rel TEXT PRIMARY KEY, companion_rel TEXT NOT NULL, companion_hash TEXT NOT NULL, "
                 "object_key TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL, "
                 "resident_only INTEGER NOT NULL, reference TEXT)")
    conn.execute(f"CREATE INDEX IF NOT EXISTS media_bindings{index}_object "
                 f"ON media_bindings{table}(object_key, binary_rel)")
    conn.execute(f"CREATE INDEX IF NOT EXISTS media_bindings{index}_companion ON media_bindings{table}(companion_rel)")
    # The owner total groups the bindings by version in index order, with no sort and no table lookup (D1).
    conn.execute(f"CREATE INDEX IF NOT EXISTS media_bindings{index}_version ON media_bindings{table}("
                 "json_extract(reference, '$.object'), json_extract(reference, '$.version'), size, sha256, reference) "
                 "WHERE reference IS NOT NULL")
    conn.execute(f"CREATE INDEX IF NOT EXISTS media_bindings{index}_digest ON media_bindings{table}(sha256, size)")
    conn.execute(f"CREATE TABLE IF NOT EXISTS media_reference_rows{table} ("
                 "companion_rel TEXT PRIMARY KEY, counted INTEGER NOT NULL, flagged INTEGER NOT NULL, "
                 "displaced INTEGER NOT NULL, object TEXT, version TEXT, sha256 TEXT, size INTEGER, reference TEXT, "
                 "binary_rel TEXT, owned INTEGER NOT NULL, reason TEXT, names_reference INTEGER NOT NULL DEFAULT 1)")
    conn.execute(f"CREATE INDEX IF NOT EXISTS media_reference_rows{index}_version "
                 f"ON media_reference_rows{table}(object, version) WHERE counted = 1")
    conn.execute(f"CREATE INDEX IF NOT EXISTS media_reference_rows{index}_binary "
                 f"ON media_reference_rows{table}(binary_rel) WHERE binary_rel IS NOT NULL")
    conn.execute(f"CREATE INDEX IF NOT EXISTS media_reference_rows{index}_unknown "
                 f"ON media_reference_rows{table}(flagged, companion_rel) WHERE counted = 0")
    conn.execute(f"CREATE INDEX IF NOT EXISTS media_reference_rows{index}_unknown_path "
                 f"ON media_reference_rows{table}(companion_rel) WHERE counted = 0")
    conn.execute(f"CREATE TABLE IF NOT EXISTS media_policy_filings{table} ("
                 f"binary_rel TEXT PRIMARY KEY REFERENCES media_bindings{table}(binary_rel) ON DELETE CASCADE, "
                 "companion_hash TEXT NOT NULL, refs TEXT NOT NULL)")


def initialize(conn: sqlite3.Connection) -> None:
    """Add derived facts and captured pin identities without rewriting canonical state."""
    _create_witness_table(conn, _CACHE_WITNESSES)
    _create_projection_tables(conn)
    media_version_counts.create(conn)
    # A pin captures the acquired object's identity. Joining its current filing later
    # would silently move that pin when a companion changes.
    side = {row[1] for row in conn.execute("PRAGMA table_info(media_reference_rows)")}
    if side and "names_reference" not in side:
        # Rows that predate the column name a reference, which keeps their total unknown until the next rebuild.
        conn.execute("ALTER TABLE media_reference_rows ADD COLUMN names_reference INTEGER NOT NULL DEFAULT 1")
    for table in ("media_access", "jobs"):
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if columns and "object_key" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN object_key TEXT")
        if columns:
            conn.execute(f"CREATE INDEX IF NOT EXISTS {table}_object_key ON {table}(object_key)")
        if table == "media_access":
            # These are fixed acquisition-proof columns in the media ledger schema.
            for field in ("object_identity", "object_sha256"):
                if field not in columns:
                    conn.execute(f"ALTER TABLE media_access ADD COLUMN {field} TEXT")


# The staged swap (design D6). A store-mode rebuild fills a staged twin of each projected table outside the
# mutation boundary, then publishes by renaming inside one ledger transaction (`_store_publication`). SQLite
# keeps a table's declared indexes under their own names across a rename, and its implicit `sqlite_autoindex_*`
# names track the table's name, so fixed staged table names are safe while each generation's declared index
# names differ.
# The child goes first. SQLite rewrites each policy table's foreign key when its matching binding table moves.
_SWAP_TABLES = (
    "media_policy_filings", "media_bindings", "media_reference_rows", "media_cache", _CACHE_WITNESSES,
    media_version_counts.COUNTS, media_version_counts.FIGURES,
)
# Keep the old package's named indexes on empty tables so its first open never rebuilds them.
_FORMER_TABLES = frozenset(("media_bindings", "media_reference_rows", "media_cache", media_version_counts.FIGURES))
_STAGE_ROWS = REPLAY_ROWS


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                        (name,)).fetchone() is not None


def _create_staged(conn: sqlite3.Connection, generation: int) -> None:
    """Create each staged twin with its live columns and equivalent, distinctly named, indexes (D6)."""
    from .media_jobs import index_media_cache, media_cache_columns

    suffix = f"_staged_{generation}"
    _create_projection_tables(conn, table="_staged", index=suffix)
    conn.execute(f"CREATE TABLE IF NOT EXISTS media_cache_staged ({media_cache_columns()})")
    index_media_cache(conn, table="media_cache_staged", index=f"media_cache{suffix}_candidates")
    _create_witness_table(conn, f"{_CACHE_WITNESSES}_staged")
    media_version_counts.create(conn, suffix="_staged", generation=generation)


def _install_journal(conn: sqlite3.Connection) -> None:
    """Keep one revision per dirty key. Read-time changes need a refresh but cannot invalidate custody."""
    conn.execute("CREATE TABLE media_cache_journal ("
                 "binary_rel TEXT PRIMARY KEY, revision INTEGER NOT NULL, custody INTEGER NOT NULL)")
    _create_witness_table(conn, _WITNESS_JOURNAL, rowid=True)
    conn.execute(f"CREATE TRIGGER {_WITNESS_JOURNAL}_ins AFTER INSERT ON {_CACHE_WITNESSES} "
                 f"BEGIN INSERT OR IGNORE INTO {_WITNESS_JOURNAL} "
                 "VALUES (NEW.binary_rel, NEW.reference, NEW.sha256); END")

    def dirty(key: str, custody: str) -> str:
        return ("INSERT INTO media_cache_journal VALUES "
                f"({key}, 1, {custody}) ON CONFLICT(binary_rel) DO UPDATE "
                "SET revision = revision + 1, custody = MAX(custody, excluded.custody);")

    changed = ("OLD.binary_rel IS NOT NEW.binary_rel OR OLD.reference IS NOT NEW.reference "
               "OR OLD.sha256 IS NOT NEW.sha256")
    conn.execute("CREATE TRIGGER media_cache_journal_ins AFTER INSERT ON media_cache "
                 f"BEGIN {dirty('NEW.binary_rel', '1')} END")
    conn.execute("CREATE TRIGGER media_cache_journal_del AFTER DELETE ON media_cache "
                 f"BEGIN {dirty('OLD.binary_rel', '1')} END")
    conn.execute("CREATE TRIGGER media_cache_journal_upd AFTER UPDATE ON media_cache BEGIN "
                 f"{dirty('NEW.binary_rel', f'({changed})')} "
                 "INSERT INTO media_cache_journal SELECT OLD.binary_rel, 1, 1 "
                 "WHERE OLD.binary_rel IS NOT NEW.binary_rel ON CONFLICT(binary_rel) DO UPDATE "
                 "SET revision = revision + 1, custody = 1; END")


def _stop_journal(conn: sqlite3.Connection) -> None:
    for name in ("media_cache_journal_ins", "media_cache_journal_del", "media_cache_journal_upd",
                 f"{_WITNESS_JOURNAL}_ins"):
        conn.execute(f"DROP TRIGGER IF EXISTS {name}")


def checkpoint(conn: sqlite3.Connection) -> Checkpoint:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (_STATE,)).fetchone()
    if row is None:
        return Checkpoint()
    try:
        state = Checkpoint(**json.loads(row[0]))
        if (type(state.generation) is not int or state.generation < 0 or type(state.complete) is not bool
                or type(state.policy_projection) is not bool
                or any(value is not None and (type(value) is not int or value < 0)
                       for value in (state.revision, state.seq))
                or state.policy is not None and not originals.is_sha256(state.policy)):
            return Checkpoint()
        return state
    except (TypeError, ValueError):
        return Checkpoint()  # A lost or older projection is unknown, never an empty archive.


def _record(conn: sqlite3.Connection, state: Checkpoint) -> None:
    from dataclasses import asdict

    conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (_STATE, json.dumps(asdict(state), separators=(",", ":"))))


def _meta(conn: sqlite3.Connection, key: str) -> object:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    try:
        return json.loads(row[0])
    except (TypeError, ValueError, RecursionError):
        return None  # a record that cannot be read is no record


def _put_meta(conn: sqlite3.Connection, key: str, value: object) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, json.dumps(value, separators=(",", ":"))))


def side_generation(conn: sqlite3.Connection) -> int | None:
    """The checkpoint generation that the side table matches, or None when no delta or rebuild wrote one."""
    value = _meta(conn, _SIDE)
    return value if type(value) is int else None


@dataclass(frozen=True, slots=True)
class TotalStamp:
    """The published running total and the exact checkpoint and side generation that wrote it (design D1).

    A reader uses the total only with that exact pair; anything else wrote the projection without it.
    """

    checkpoint: Checkpoint
    side: int | None
    used_bytes: int
    conflicts: int


def _total_stamp(conn: sqlite3.Connection) -> TotalStamp | None:
    value = _meta(conn, _TOTAL)
    if not isinstance(value, dict):
        return None
    try:
        state = Checkpoint(**value["checkpoint"])
    except (KeyError, TypeError):
        return None
    used, conflicts, side = value.get("used_bytes"), value.get("conflicts"), value.get("side")
    if (type(used) is not int or used < 0 or type(conflicts) is not int or conflicts < 0
            or (side is not None and type(side) is not int)):
        return None
    return TotalStamp(state, side, used, conflicts)


def _put_total(conn: sqlite3.Connection, state: Checkpoint, side: int | None, used: int, conflicts: int) -> None:
    from dataclasses import asdict

    _put_meta(conn, _TOTAL, {"checkpoint": asdict(state), "side": side,
                             "used_bytes": used, "conflicts": conflicts})


def _total_matches(conn: sqlite3.Connection, state: Checkpoint, side: int | None) -> bool:
    """Whether the ledger holds a running total that exactly this checkpoint and side generation wrote (D1)."""
    stamp = _total_stamp(conn)
    return stamp is not None and stamp.checkpoint == state and stamp.side == side


def _needs_total(vault: Path) -> bool:
    """Whether the owner total comes from this projection, so a delta or rebuild must keep its stamp (D1, D4)."""
    config = originals.configuration(vault)
    return config is not None and counts_allowance(vault, config)


def _identity(conn: sqlite3.Connection) -> AuditRow | None:
    row = _audit_row_record(_meta(conn, _IDENTITY))
    if row is None or any(type(value) is not int for value in (row.seq, row.device, row.inode)):
        return None
    return row


def failed_rebuild(conn: sqlite3.Connection) -> FailedRebuild | None:
    """The last rebuild that failed as a whole, as the ledger records it for every process (D4), or None."""
    value = _meta(conn, _FAILED)
    if not isinstance(value, dict) or type(value.get("generation")) is not int:
        return None
    blockers = value.get("blockers")
    named = tuple((str(item[0]), str(item[1])) for item in blockers
                  if isinstance(item, list) and len(item) == 2) if isinstance(blockers, list) else ()
    return FailedRebuild(value["generation"], named, str(value.get("process")))


def _record_failure(vault: Path, blockers: Iterable[tuple[str, str]]) -> None:
    from .media_allowance import BLOCKERS_SHOWN

    ledger = _ledger(vault, create=False)
    if not ledger.path.exists():
        return
    named = sorted(dict.fromkeys(blockers))[:BLOCKERS_SHOWN]
    with closing(ledger._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if _created(conn):
            _put_meta(conn, _FAILED, {"generation": checkpoint(conn).generation,
                                      "blockers": [list(item) for item in named], "process": _PROCESS})


def _now() -> float:
    """The clock that a stall's age reads. Its record crosses processes, so a monotonic clock cannot serve."""
    return time.time()


@dataclass(frozen=True, slots=True)
class _Stall:
    """The follow's lagging passes at one audit row: the row's identity, the first pass's time, and the last causes."""

    identity: AuditRow
    since: float
    passes: int
    blockers: tuple[tuple[str, str], ...]

    def stands(self) -> bool:
        return self.passes >= STALL_PASSES and _now() - self.since >= STALL_SECONDS


def _stall(conn: sqlite3.Connection) -> _Stall | None:
    value = _meta(conn, _STALLED)
    if not isinstance(value, dict) or (identity := _audit_row_record(value.get("identity"))) is None:
        return None
    since, passes, blockers = value.get("since"), value.get("passes"), value.get("blockers")
    if type(since) not in (int, float) or type(passes) is not int or not isinstance(blockers, list):
        return None
    named = tuple((str(item[0]), str(item[1])) for item in blockers if isinstance(item, list) and len(item) == 2)
    return _Stall(identity, float(since), passes, named)


def stalled_follow(conn: sqlite3.Connection) -> tuple[tuple[str, str], ...]:
    """The notes or files that keep the follow stuck at the projection's audit row, once that stall stands; else ().

    The caller holds one ledger read transaction. A stall stands after STALL_PASSES lagging passes over at least
    STALL_SECONDS at the very row that the complete projection followed. Any publication clears it.
    """
    record = _stall(conn)
    if record is None or not record.stands():
        return ()
    state = checkpoint(conn)
    if not state.complete or record.identity.seq != state.seq or record.identity != _identity(conn):
        return ()
    return record.blockers


def _note_lag(ledger, identity: AuditRow, blockers: Iterable[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    """Count one lagging pass of the follow at ``identity``, and return its blockers once the stall stands.

    A pass at another row starts a new count. A busy ledger, which the follow never waits on, as its publication
    does not, costs only this pass's count.
    """
    from .media_allowance import BLOCKERS_SHOWN

    named = tuple(sorted(dict.fromkeys(blockers))[:BLOCKERS_SHOWN])
    try:
        with closing(ledger._connect(timeout=0)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if not _created(conn):
                return ()
            record = _stall(conn)
            if record is None or record.identity != identity:
                record = _Stall(identity, _now(), 0, ())
            record = replace(record, passes=record.passes + 1, blockers=named)
            _put_meta(conn, _STALLED, {"identity": asdict(identity), "since": record.since, "passes": record.passes,
                                       "blockers": [list(item) for item in named]})
    except RACES as error:
        log.info("media binding follow could not count a lagging pass: %s", _reason(error))
        return ()
    return record.blockers if record.stands() else ()


def _side_table(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                        "AND name = 'media_reference_rows'").fetchone() is not None


def flagged_companions(vault: Path, *, batch: int = 1024) -> Iterator[str]:
    """Each page whose unknown row is flagged, in path order: it holds no binding row, so `unreferenced` omits it.

    Read it under the same checkpoint as `unreferenced`, which checks that the side table is in step.
    """
    ledger = _ledger(vault, create=False)
    if not ledger.path.exists():
        return
    after = ""
    while True:
        # Keyset pages bound each read; a connection is held only while one page is read.
        with closing(ledger._connect(readonly=True)) as conn:
            if not _side_table(conn):
                return
            page = [row[0] for row in conn.execute(
                "SELECT companion_rel FROM media_reference_rows WHERE counted = 0 AND flagged = 1 "
                "AND companion_rel > ? ORDER BY companion_rel LIMIT ?", (after, batch))]
        yield from page
        if len(page) < batch:
            return
        after = page[-1]


def flagged_pages(conn: sqlite3.Connection, *, limit: int = 5) -> tuple[tuple[str, str], ...]:
    """Up to `limit` pages whose unknown row stops eviction, with their reasons, in path order."""
    if not _side_table(conn):
        return ()
    return tuple((row[0], row[1] or "") for row in conn.execute(
        "SELECT companion_rel, reason FROM media_reference_rows WHERE counted = 0 AND flagged = 1 "
        "ORDER BY companion_rel LIMIT ?", (limit,)))


def _head(view) -> int:
    return view.connection.execute("SELECT COALESCE(MAX(seq), 0) FROM store_audit").fetchone()[0]


#: How the store's WAL bound names this module's snapshots (`connection.pinned_read`).
_SNAPSHOT_HOLDER = "media allowance"


@contextmanager
def _source_snapshot(vault: Path) -> Iterator[tuple[StoreSnapshot, tuple[int, int]]]:
    """Pin the audit and the store file's device and inode, and detect a replacement file.

    The file and the audit row at the followed position identify that position. The schema cookie does not: the
    collection store runs DDL in this database in normal work (index builds, typed-storage migrations, schema
    upgrades), and each would withdraw the projection. A restore into the same file leaves the followed position
    past the head or puts another row there; one that reproduces that exact row (seq, revision, second and path)
    is not detected.
    """
    from .vault_store import read

    path = store_connection.store_path(vault)
    before = path.stat()
    with read.snapshot(vault, join_request=False, holder=_SNAPSHOT_HOLDER) as view:
        after = path.stat()
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            raise OSError("the store file changed while opening its audit snapshot")
        yield view, (after.st_dev, after.st_ino)


def _audit_row(store: sqlite3.Connection, seq: int, source: tuple[int, int]) -> AuditRow:
    row = store.execute("SELECT seq, revision, at, path FROM store_audit WHERE seq = ?", (seq,)).fetchone()
    return AuditRow(*(row or (seq, None, None, None)), *source)


def _created(conn: sqlite3.Connection) -> bool:
    # The ledger file exists before its creator commits the schema; until then it holds no bindings.
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'media_bindings'").fetchone() is not None


def _ledger(vault: Path, *, create: bool = True):
    from .media_jobs import MediaJobStore

    return MediaJobStore(vault, create=create)


def withdraw(vault: Path) -> Checkpoint | None:
    """Durably withdraw completeness before a canonical install or external debounce."""
    ledger = _ledger(vault, create=False)
    if not ledger.path.exists():
        return None  # With no ledger, no eviction has a complete projection to consume.
    with closing(ledger._connect()) as conn:
        conn.execute("PRAGMA synchronous=FULL")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if not _created(conn):
                return None  # A ledger still being created holds no complete projection to withdraw.
            before = checkpoint(conn)
            _record(conn, replace(before, generation=before.generation + 1, complete=False))
        return before


def policy_key(vault: Path) -> str:
    """One digest of the media configuration that the binding rows derive from; another key needs a rebuild.

    It leaves out the allowance size, which no binding row depends on: the owner total is compared with the live
    size, so a new size decides the next admission. A configured allowance needs instead the running total that
    exactly this checkpoint stamped (`_needs_total`), so turning it on rebuilds only when that total is stale.
    """
    from .media_protection import POLICY_FIELD

    config = originals.configuration(vault)
    placement: object = config
    if config is not None:
        placement = {name: value for name, value in config.items() if name != "allowance_bytes"}
        if POLICY_FIELD in config:
            # Placement needs to know whether to capture references. Goals use the live policy.
            placement = (
                "policy-filings-v1", original_pool.enabled(vault),
                {name: value for name, value in placement.items() if name != POLICY_FIELD},
            )
    keyed = (_RULE, placement)
    return hashlib.sha256(json.dumps(keyed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def object_key(vault: Path, binary_rel: str, digest: str | None = None, *, pooled: bool | None = None,
               bound: str | None = None) -> str:
    """An ordinary file's location stays distinct, even when another file has equal bytes.

    ``bound`` is the path that the binding's companion names, when a Trash placement maps it to ``binary_rel``.
    A Trash entry's bytes stay at its own path (`originals.may_pool`).
    """
    if digest is None:
        snapshot = originals.original_state(vault, binary_rel)
        digest = snapshot.binary_sha256
        if snapshot.local_path is not None:
            return snapshot.local_path.relative_to(vault).as_posix()
    if digest is None or not originals.may_pool(binary_rel if bound is None else bound):
        return binary_rel
    if pooled is None:
        pooled = original_pool.enabled(vault)
    if pooled and not trash_metadata.binary_exists(vault, binary_rel, inspect=reserved_paths.inspect_generic_file):
        return original_pool.object_path(vault, digest).relative_to(vault).as_posix()
    return binary_rel


def snapshot_key(vault: Path, snapshot: originals.OriginalSnapshot) -> str:
    """Name the physical cache row without borrowing another filing's recovery reference."""
    return (snapshot.local_path or snapshot.path).relative_to(vault).as_posix()


def coalesce_cache(conn: sqlite3.Connection, keys: Iterable[str] | None = None, *, aliases: bool = True) -> None:
    """Merge affected physical rows, retaining read age but never inventing byte verification.

    The caller owns the ledger transaction. A full merge belongs only to the
    background census. Store replay supplies both spellings of each changed filing and leaves the other
    filings alone. Their physical rows already use the binding keys at the replay's starting checkpoint.
    """
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS cache_objects (object_key TEXT PRIMARY KEY)")
    conn.execute("DELETE FROM cache_objects")
    if keys is not None:
        conn.executemany("INSERT OR IGNORE INTO cache_objects VALUES (?)", ((key,) for key in keys))
    scope = "" if keys is None else " WHERE c.binary_rel IN (SELECT object_key FROM cache_objects)"
    if keys is not None and aliases:
        scope += (" OR c.binary_rel IN (SELECT b.binary_rel FROM cache_objects k "
                  "CROSS JOIN media_bindings b ON b.object_key = k.object_key)")
    conn.execute("DROP TABLE IF EXISTS temp.cache_merge")
    conn.execute(
        "CREATE TEMP TABLE cache_merge AS SELECT c.binary_rel AS previous, "
        "CASE WHEN c.sha256 = b.sha256 AND (c.size IS NULL OR c.size = b.size) "
        "THEN b.object_key ELSE c.binary_rel END AS physical, c.* "
        "FROM media_cache c LEFT JOIN media_bindings b ON b.binary_rel = c.binary_rel" + scope)
    if conn.execute("SELECT 1 FROM cache_merge GROUP BY physical "
                    "HAVING MIN(sha256) != MAX(sha256) OR MIN(size) != MAX(size) LIMIT 1").fetchone():
        raise ValueError("physical cache rows disagree about one original")
    _preserve_cache_witnesses(conn, "SELECT previous, reference, sha256 FROM cache_merge WHERE previous <> physical")
    conn.execute("DELETE FROM media_cache WHERE binary_rel IN (SELECT previous FROM cache_merge)")
    _write_coalesced_cache(conn, "media_cache")
    conn.execute("DROP TABLE cache_merge")


def _write_coalesced_cache(conn: sqlite3.Connection, destination: str) -> None:
    conn.execute(
        f"INSERT INTO {destination}(binary_rel, reference, sha256, identity, last_read, size, evicted, owner_read) "
        "SELECT physical, MIN(reference), MIN(sha256), "
        # Moving a row is not a byte verification: only an existing physical proof survives.
        "MAX(CASE WHEN previous = physical THEN identity ELSE '' END), MAX(last_read), "
        "CASE WHEN MIN(size) = MAX(size) THEN MAX(size) ELSE NULL END, MIN(evicted), MAX(owner_read) "
        "FROM cache_merge GROUP BY physical")


def record_cache_witness(conn: sqlite3.Connection, binary_rel: str, reference: str, digest: str) -> None:
    """Record the filing proof from a trusted cache writer that stores bytes under a physical key."""
    conn.execute(f"INSERT OR IGNORE INTO {_CACHE_WITNESSES} VALUES (?, ?, ?)", (binary_rel, reference, digest))


def _preserve_cache_witnesses(conn: sqlite3.Connection, source: str, *, destination: str = _CACHE_WITNESSES) -> None:
    # Trusted cache writers used compact sorted JSON. A drain row may come from a companion alone and used spaces.
    conn.execute(f"INSERT OR IGNORE INTO {destination} SELECT * FROM ({source}) "
                 "WHERE CASE WHEN json_valid(reference) THEN reference = json(reference) ELSE 0 END")


def preserve_drain_cache_witnesses(conn: sqlite3.Connection) -> None:
    """Retain trusted cache receipts before the drain fills physical rows from the companion census."""
    _preserve_cache_witnesses(conn, "SELECT c.binary_rel, c.reference, c.sha256 FROM media_cache c "
                              "JOIN drain_census d ON d.object_key = c.binary_rel "
                              "WHERE d.present = 0 AND d.binary_rel = c.binary_rel")


def _cache_witness(*, suffix: str = "", receipts: bool = True) -> str:
    match = "WHERE c.binary_rel = w.binary_rel AND c.reference = w.reference AND c.sha256 = w.sha256"
    proof = f"SELECT 1 FROM media_cache{suffix} c {match}"
    if receipts:
        proof += f" UNION ALL SELECT 1 FROM {_CACHE_WITNESSES}{suffix} c {match}"
    return f"EXISTS ({proof})"


def recorded_cache_versions(conn: sqlite3.Connection, wanted: list[tuple[str, str, str]]) -> list[bool]:
    """Check exact filing receipts in the cache and in the receipts retained by its writers."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type = 'table' "
                                           "AND name IN ('media_cache', ?)", (_CACHE_WITNESSES,))}
    if "media_cache" not in tables:
        return [False] * len(wanted)
    proof = _cache_witness(receipts=_CACHE_WITNESSES in tables)
    found = []
    for start in range(0, len(wanted), 500):
        rows = conn.execute(
            "WITH wanted AS (SELECT key, json_extract(value, '$[0]') AS binary_rel, "
            "json_extract(value, '$[1]') AS reference, json_extract(value, '$[2]') AS sha256 FROM json_each(?)) "
            f"SELECT {proof} FROM wanted w ORDER BY key", (json.dumps(wanted[start:start + 500]),),
        )
        found.extend(bool(row[0]) for row in rows)
    return found


def from_page(vault: Path, rel: str, data: bytes, *, selected: Basis | None = None,
              placements: trash_metadata.PlacementCensus | None = None, include_retired: bool = False,
              displaced: bool = False) -> Binding | None:
    """Derive one companion's facts without reading any original bytes.

    A page that binds a reference away from its original's companion path raises
    `originals.DisplacedReference`. A caller that has confirmed that reference from the media ledger
    passes ``displaced`` to get the facts of the binding that the page names.
    """
    fields, _body, marker = _parse(data)
    return _derive(vault, rel, data, fields, marker, selected=selected, placements=placements,
                   include_retired=include_retired, displaced=displaced)


def _parse(data: bytes) -> tuple[dict[str, object], str, object]:
    from .vault import parse_frontmatter

    return parse_frontmatter(data.decode("utf-8"), custody=True)


def _names_no_original(data: bytes) -> bool:
    try:
        return originals.refused_header_names_none(data.decode("utf-8"))
    except UnicodeDecodeError:
        return False  # Text that cannot be read proves nothing about what it names.


#: The number that Trash puts into a file name whose slot is taken (`delete_file.free_trash_path`).
_TRASH_NUMBER = re.compile(r"-\d+(?=\.)")
#: What `delete_file.planned_trash_path` writes before a file name: the time, then each folder. A file name can hold
#: the same signs, so each place where one ends may be the start of the name.
_TRASH_PREFIX = re.compile(r"(?=(\d{6}-|__))")


def _name_key(path: str) -> str:
    """The file name of ``path``, compared as Trash writes it (NFKC) and without letter case."""
    return unicode_forms.normalize("NFKC", PurePosixPath(path).name).casefold()


class Recorded:
    """What the media ledger still knows of a page that lost its own fields. It is read once, when the first page asks.

    The file name of every recorded original, without its folder, because the page may have been moved or deleted since.
    A namesake elsewhere then keeps the page unknown, which refuses offload but loses no count. And the original that
    each side row names for its page, which a displaced page or one that the store does not own has under any name.
    """

    def __init__(self, vault: Path) -> None:
        self._vault = vault
        self._names: frozenset[str] | None = None
        self.rows: dict[str, str] = {}
        #: The broken pages for which no row names an original, with the reason of each.
        self.unbound: list[tuple[str, str]] = []

    def _load(self) -> None:
        if self._names is None:
            self._names = self._read()

    def _read(self) -> frozenset[str]:
        ledger = _ledger(self._vault, create=False)
        if not ledger.path.exists():
            return frozenset()
        with closing(ledger._connect(readonly=True)) as conn:
            known = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "media_reference_rows" in known:
                self.rows.update(conn.execute("SELECT companion_rel, binary_rel FROM media_reference_rows "
                                              "WHERE binary_rel IS NOT NULL"))
            return frozenset(
                _name_key(row[0])
                for table in ("media_cache", _CACHE_WITNESSES, "media_bindings", "media_reference_rows") if table in known
                for row in conn.execute(f"SELECT binary_rel FROM {table} WHERE binary_rel IS NOT NULL"))  # noqa: S608

    @staticmethod
    def originals_named(page: str) -> frozenset[str]:
        """The names (`_name_key`) of the originals whose companion can have this page's file name.

        A name that Trash changed is also read without its time, its folders and its number.
        """
        from .preserve import markdown_originals

        name = PurePosixPath(page).name
        names = {name, *(name[found.end(1):] for found in _TRASH_PREFIX.finditer(name))}
        names |= {one[:found.start()] + one[found.end():] for one in names for found in _TRASH_NUMBER.finditer(one)}
        return frozenset(_name_key(original) for one in names for original in (one[:-3], *markdown_originals(one)))

    def names_original(self, page: str) -> bool:
        """Whether a side row names an original for this page, or one is recorded whose companion has its file name."""
        self._load()
        return page in self.rows or not self._names.isdisjoint(self.originals_named(page))

    def leaves_out(self, rel: str, data: bytes, error: BaseException) -> bool:
        """Whether a page that the custody parser refused can be left out: neither its text nor the ledger names an original."""
        self._load()
        if rel in self.rows:
            return False
        self.unbound.append((rel, _TOO_DEEP if isinstance(error, RecursionError) else _reason(error)))
        return _names_no_original(data) and not self.names_original(rel)


def _derive(vault: Path, rel: str, data: bytes, fields: dict[str, object], marker: object, *,
            selected: Basis | None, placements: trash_metadata.PlacementCensus | None, include_retired: bool,
            displaced: bool, resolved_root: Path | None = None) -> Binding | None:
    from .vault import canonical_vault_rel

    binary = originals.binary_binding(fields)
    if marker is None or binary is None:
        if originals.bound_path(fields) is not None:
            raise ValueError("an original companion has incomplete identity")
        return None
    own_placements = placements is None
    if own_placements:
        placements = trash_metadata.PlacementCensus(vault)
    try:
        binary = placements.resolve(rel, fields)
    except originals.DisplacedReference as error:
        if not displaced:
            raise
        binary = error.binary
    digest = hashlib.sha256(data).hexdigest()
    retired = not include_retired and placements.retired_source(rel, fields, digest)
    if own_placements:
        placements.require_current()
    if retired:
        return None
    if binary is None:
        raise ValueError("an original companion has incomplete identity")
    if (canonical_vault_rel(vault, binary.path, resolved_root=resolved_root) != binary.path
            or reserved_paths.classify_logical(binary.path).blocked):
        raise ValueError("an original companion has an unsafe path")
    reference = originals.stored_reference(fields.get("stored_object"))
    if "stored_object" in fields and reference is None:
        raise ValueError("an original companion has an incomplete recovery reference")
    selected = selected if selected is not None else basis(vault)
    policy_refs = _listed_refs(fields, reference) if selected.policy_projection else None
    if reference is not None and reference.store != selected.store:
        reference = None
    bounds = selected.bounds
    resident = (originals.is_note_path(binary.path) or "data_file" in fields
                or bounds is None or bounds.classify(binary.size) == media_capacity.RESIDENT)
    key = object_key(vault, binary.path, binary.sha256, pooled=selected.pooled, bound=originals.bound_path(fields))
    return Binding(binary.path, rel, digest, key, binary.sha256,
                   binary.size, resident, None if reference is None else json.dumps(reference.fields(), sort_keys=True),
                   policy_refs)


def _listed_refs(fields: dict[str, object], reference: originals.StoredObject | None) -> str | None:
    listed = fields.get(originals.REPLICAS, [])
    if not isinstance(listed, list):
        return None
    references = originals.replica_references(listed)
    if len(references) != len(listed):
        return None
    if reference is not None:
        references = (reference, *references)
    return json.dumps([ref.fields() for ref in references], sort_keys=True, separators=(",", ":"))


def _binding_values(binding: Binding) -> tuple:
    return (binding.binary_rel, binding.companion_rel, binding.companion_hash, binding.object_key,
            binding.sha256, binding.size, int(binding.resident_only), binding.reference)


def _put(conn: sqlite3.Connection, bindings: Iterable[Binding]) -> None:
    bindings = tuple(bindings)
    changed = conn.executemany("INSERT INTO media_bindings VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                 "ON CONFLICT(binary_rel) DO UPDATE SET companion_rel=excluded.companion_rel, "
                 "companion_hash=excluded.companion_hash, object_key=excluded.object_key, sha256=excluded.sha256, "
                 "size=excluded.size, resident_only=excluded.resident_only, reference=excluded.reference "
                 "WHERE media_bindings.companion_rel = excluded.companion_rel",
                 (_binding_values(binding) for binding in bindings)).rowcount
    if changed != len(bindings):
        # A new companion must not erase another companion's retention requirement.
        raise ValueError("canonical companions disagree about one filing")
    _put_policy_filings(conn, bindings)


def _put_policy_filings(conn: sqlite3.Connection, bindings: Iterable[Binding]) -> None:
    conn.executemany(
        "INSERT INTO media_policy_filings VALUES (?, ?, ?) "
        "ON CONFLICT(binary_rel) DO UPDATE SET companion_hash=excluded.companion_hash, refs=excluded.refs",
        ((binding.binary_rel, binding.companion_hash, binding.policy_refs)
         for binding in bindings if binding.policy_refs is not None),
    )


def apply_delta(vault: Path, paths: Iterable[str], bindings: Iterable[Binding], *,
                expected: Checkpoint, revision: int | None = None, seq: int | None = None) -> bool:
    """Replace exact path facts and their source checkpoint in one ledger transaction."""
    ledger = _ledger(vault)
    bindings = tuple(bindings)
    with closing(ledger._connect()) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            current = checkpoint(conn)
            if current.generation != expected.generation + 1 or current.complete:
                return False
            conn.executemany("DELETE FROM media_bindings WHERE companion_rel = ? OR binary_rel = ?",
                             ((rel, rel) for rel in paths))
            _put(conn, bindings)
            coalesce_cache(conn, (binding.object_key for binding in bindings))
            complete = expected.complete and (not expected.policy_projection or expected.policy == policy_key(vault))
            _record(conn, replace(expected, generation=current.generation, complete=complete, revision=revision, seq=seq))
    return True


@dataclass(frozen=True, slots=True)
class PreparedDelta:
    paths: tuple[str, ...]
    bindings: tuple[Binding, ...]


@dataclass(frozen=True, slots=True)
class FileChange:
    before: Checkpoint
    forward: PreparedDelta
    inverse: PreparedDelta


@dataclass(slots=True)
class _Operation:
    vault: Path
    before: Checkpoint
    paths: set[str] = field(default_factory=set)


_operation: ContextVar[_Operation | None] = ContextVar("media_binding_operation", default=None)


@contextmanager
def operation(vault: Path, paths: Iterable[str]) -> Iterator[None]:
    """Withdraw completeness once around a compound file-mode change, then apply one exact delta.

    A move or Trash transition renames files before its own batch runs. The batch alone would repair only
    its paths and leave the renamed source's row behind. Inside this scope a nested batch adds its paths
    instead of withdrawing again. Success applies one delta over every path; any exception leaves the
    projection incomplete for the background census. Store mode has its own boundary (`follow_store`).
    """
    vault = Path(vault).resolve()
    active = _operation.get()
    if active is not None and active.vault == vault:
        active.paths.update(paths)
        yield
        return
    ledger = _ledger(vault, create=False)
    from .vault_store import mode

    before = (withdraw(vault) if ledger.path.exists() and _tracks_bindings(vault, ledger)
              and not mode.store_mode_for_reads(vault) else None)
    if before is None:
        yield
        return
    scope = _Operation(vault, before, set(paths))
    token = _operation.set(scope)
    try:
        yield
    finally:
        _operation.reset(token)
    try:
        delta = prepare_delta(vault, scope.paths)
        apply_delta(vault, delta.paths, delta.bindings, expected=before)
    except Exception:  # noqa: BLE001 - derived failure cannot undo an acknowledged canonical outcome
        log.warning("physical binding update remains incomplete; background recovery will retry", exc_info=True)


def begin_file_change(vault: Path, images: Mapping[str, bytes], installed: Iterable[str]) -> FileChange | None:
    """Prepare exact facts, then withdraw completeness before the first ordinary-file install."""
    active = _operation.get()
    if active is not None and active.vault == Path(vault).resolve():
        active.paths.update(installed)
        return None  # The enclosing operation already withdrew completeness and applies one delta.
    ledger = _ledger(vault, create=False)
    if not ledger.path.exists() or not _tracks_bindings(vault, ledger):
        return None
    from .vault_store import mode

    if mode.store_mode_for_reads(vault):
        return None  # The canonical store's revision supplies its publication boundary.
    paths = tuple(installed)
    try:
        selected = basis(vault)
        inverse = prepare_delta(vault, paths, selected=selected)
        forward = prepare_delta(vault, paths, images=images, selected=selected)
        if not inverse.bindings and not forward.bindings:
            return None
        # A staged ordinary binary wins over a same-digest pooled object in a mixed archive.
        forward = PreparedDelta(forward.paths, tuple(
            replace(binding, object_key=binding.binary_rel) if binding.binary_rel in paths else binding
            for binding in forward.bindings))
    except (OSError, ValueError, RecursionError, reserved_paths.ReservedPathLeafError):
        withdraw(vault)
        return None  # Unknown inventory retains bytes; it does not refuse a filing.
    # If this durable withdrawal fails, publishing changed bindings would make
    # previously complete eviction facts unsafe. Only that publication must retry.
    before = withdraw(vault)
    return None if before is None else FileChange(before, forward, inverse)


def finish_file_change(vault: Path, change: FileChange | None, *, committed: bool) -> None:
    """A failed derived update keeps eviction disabled and leaves canonical acknowledgement alone."""
    if change is None:
        return
    try:
        # A companion edit can carry its retirement metadata in this same batch.
        # Resolve the committed pair, rather than the pre-install metadata image.
        delta = prepare_delta(vault, change.forward.paths) if committed else change.inverse
        apply_delta(vault, delta.paths, delta.bindings, expected=change.before)
    except Exception:  # noqa: BLE001 - derived failure cannot undo an acknowledged canonical outcome
        log.warning("physical binding update remains incomplete; background recovery will retry", exc_info=True)


def prepare_delta(vault: Path, paths: Iterable[str], *, images: Mapping[str, bytes | None] | None = None,
                  selected: Basis | None = None) -> PreparedDelta:
    """Read exact affected companions, including those whose ordinary binary changed."""
    paths = tuple(dict.fromkeys(paths))
    companions = {rel for rel in paths if rel.lower().endswith(".md")}
    ledger = _ledger(vault, create=False)
    if ledger.path.exists():
        with closing(ledger._connect(readonly=True)) as conn:
            # Parameter batches bound SQL size; none enumerates the archive.
            for start in range(0, len(paths), 256) if _created(conn) else ():
                batch = paths[start:start + 256]
                placeholders = ",".join("?" for _ in batch)
                companions.update(row[0] for row in conn.execute(
                    f"SELECT companion_rel FROM media_bindings WHERE binary_rel IN ({placeholders})", batch))
    selected = selected if selected is not None else basis(vault)
    recorded = Recorded(vault)
    bindings = []
    for rel in sorted(companions):
        if images is not None and rel in images:
            data = images[rel]
        else:
            try:
                # A write or a census row names the spelling on disk, so open exactly it.
                data = reserved_paths.read_generic_bytes(vault, rel, physical=True).data
            except reserved_paths.ReservedPathLeafError as error:
                if error.code != "MISSING":
                    raise
                data = None
        if data is None:
            continue
        try:
            binding = from_page(vault, rel, data, selected=selected)
        except (ValueError, RecursionError) as error:
            if not recorded.leaves_out(rel, data, error):
                raise
            continue
        if binding is not None:
            bindings.append(binding)
    return PreparedDelta(tuple(sorted(set(paths) | companions)), tuple(bindings))


@dataclass(frozen=True, slots=True)
class PageFacts:
    """What the per-page rule gives one page: its binding row, its side row, or a displaced reference to confirm.

    ``displaced`` holds the page's `DisplacedReference`, the binding that the page names (None when it names
    none), and whether today's rebuild raises when the media ledger does not confirm it.
    """

    binding: Binding | None = None
    side: SideRow | None = None
    displaced: tuple[originals.DisplacedReference, Binding | None, bool] | None = None


class _KeptChanging(ValueError):
    """A page that the store does not own changed again when the walk read it once more (D3)."""


class _Displaced(Exception):
    """A follow or a delta met a displaced page: the trail cannot express it as binding rows (design D7)."""

    def __init__(self, path: str) -> None:
        super().__init__("a page away from its original changed")
        self.path = path


def _reason(error: BaseException) -> str:
    from .media_allowance import REASON_MAX_CHARS

    return str(error)[:REASON_MAX_CHARS] or type(error).__name__


def _unknown(rel: str, error: BaseException, *, flagged: bool, owned: bool = True,
             binary_rel: str | None = None, names_reference: bool = True) -> SideRow:
    return SideRow(rel, False, flagged=flagged and owned, binary_rel=binary_rel, owned=owned, reason=_reason(error),
                   names_reference=names_reference)


def classify(vault: Path, rel: str, data: bytes, *, selected: Basis,
             placements: trash_metadata.PlacementCensus, include_retired: bool = False,
             recorded: Recorded, owned: bool = True, prior_binary: str | None = None,
             resolved_root: Path | None = None) -> PageFacts:
    """The per-page rule that the owner census and the projection share (design D3), for one page's bytes.

    A page that the store does not own (``owned`` false) gets no binding row and no eviction flag. Raises a class
    in `RACES` for a race or a read failure; a deterministic fault of the page itself is its side row.
    """
    from .media_allowance import page_reference

    try:
        fields, _body, marker = _parse(data)
    except (ValueError, UnicodeError, RecursionError) as error:
        # The page binds nothing, as a page without those fields does. One that was bound before, or whose original
        # the ledger still records, may have lost its fields with the damage, so it stays unknown.
        if prior_binary is None and recorded.leaves_out(rel, data, error):
            return PageFacts()
        prior_binary = prior_binary or recorded.rows.get(rel)
        if not isinstance(error, RecursionError):
            return PageFacts(side=_unknown(rel, error, flagged=True, owned=owned, binary_rel=prior_binary))
        # Front matter nested too deep fails on every read of these bytes, so it is the page's fault, as a page
        # that does not parse is; a race it is not, and a follow would otherwise lag on it forever.
        return PageFacts(side=_unknown(rel, ValueError(_TOO_DEEP), flagged=True, owned=owned,
                                       binary_rel=prior_binary))
    binding = None
    # A page that had a binding and no longer names a reference may have lost it by an edit, so its bytes stay in
    # the total as unknown instead of leaving it as a page that never named an original.
    names = prior_binary is not None or "stored_object" in fields
    if owned:
        try:
            binding = _derive(vault, rel, data, fields, marker, selected=selected, placements=placements,
                              include_retired=include_retired, displaced=False, resolved_root=resolved_root)
        except originals.DisplacedReference as error:
            try:
                found = _derive(vault, rel, data, fields, marker, selected=selected, placements=placements,
                                include_retired=include_retired, displaced=True, resolved_root=resolved_root)
            except RACES:
                raise
            except (ValueError, UnicodeError) as fault:
                return PageFacts(side=_unknown(rel, fault, flagged=True, binary_rel=prior_binary,
                                               names_reference=names))
            return PageFacts(displaced=(error, found, found is not None))
        except RACES:
            raise
        except (ValueError, UnicodeError) as error:
            return PageFacts(side=_unknown(rel, error, flagged=True, binary_rel=prior_binary,
                                           names_reference=names))
        if binding is not None and binding.reference is not None:
            # A binding already resolved this placement and proved the selected store's reference.
            return PageFacts(binding=binding)
        # A witnessed Trash retirement retains the original identity on the source page.
        if prior_binary is not None and binding is None and originals.bound_path(fields) is None:
            return PageFacts(side=_unknown(rel, ValueError(_LOST_BINDING), flagged=True, binary_rel=prior_binary,
                                           names_reference=names))
    try:
        counted = None if selected.store is None else page_reference(rel, fields, selected.store, placements)
    except originals.DisplacedReference as error:
        return PageFacts(binding=binding, displaced=(error, None, False))
    except RACES:
        raise
    except (ValueError, UnicodeError) as error:
        return PageFacts(binding=binding, side=_unknown(rel, error, flagged=False, owned=owned, names_reference=names))
    if counted is None:
        return PageFacts(binding=binding)
    return PageFacts(binding=binding, side=_counted(rel, *counted, owned=owned))


def _counted(rel: str, binary: originals.BinaryBinding, reference: originals.StoredObject, *, owned: bool = True,
             displaced: bool = False) -> SideRow:
    return SideRow(rel, True, displaced=displaced, object=reference.object, version=reference.version,
                   sha256=binary.sha256, size=binary.size, reference=json.dumps(reference.fields(), sort_keys=True),
                   binary_rel=binary.path, owned=owned)


def _owned_page(rel: str) -> bool:
    from .vault_store import ownership

    return ownership.classify(rel) is ownership.Ownership.PAGE


def _skipped(rel: str) -> bool:
    """A page that the census walk never reads: not Markdown, or in a reserved family (D3)."""
    return not rel.lower().endswith(".md") or reserved_paths.classify_logical(rel).blocked


@dataclass(frozen=True, slots=True)
class _Round:
    """The rows that one follow round, or an upload's suffix, derives: what it replaces and what it writes."""

    paths: tuple[str, ...]
    companions: tuple[str, ...]
    bindings: tuple[Binding, ...]
    sides: tuple[SideRow, ...]


def _rows_naming(conn: sqlite3.Connection, binaries: Iterable[str]) -> set[str]:
    """The pages whose binding row or duplicate-filing row names one of ``binaries``, in batches of 256."""
    binaries = tuple(dict.fromkeys(binaries))
    found: set[str] = set()
    if not binaries or not _created(conn):
        return found
    side = _side_table(conn)
    for start in range(0, len(binaries), 256):
        batch = binaries[start:start + 256]
        marks = ",".join("?" for _ in batch)
        found.update(row[0] for row in conn.execute(
            f"SELECT companion_rel FROM media_bindings WHERE binary_rel IN ({marks})", batch))
        if side:
            found.update(row[0] for row in conn.execute(
                "SELECT companion_rel FROM media_reference_rows WHERE counted = 0 AND flagged = 1 AND owned = 1 "
                f"AND binary_rel IN ({marks})", batch))
    return found


_PRIOR_BATCH = 256  # the pages whose prior binaries one ledger read covers


def _published_binaries(conn: sqlite3.Connection, companions: Iterable[str]) -> dict[str, str]:
    companions = tuple(companions)
    found: dict[str, str] = {}
    if not companions or not _created(conn):
        return found
    side = _side_table(conn)
    for start in range(0, len(companions), 256):
        batch = companions[start:start + 256]
        marks = ",".join("?" for _ in batch)
        found.update((companion, binary) for companion, binary in conn.execute(
            f"SELECT companion_rel, binary_rel FROM media_bindings WHERE companion_rel IN ({marks})", batch))
        if side:
            for companion, binary in conn.execute(
                    "SELECT companion_rel, binary_rel FROM media_reference_rows WHERE counted = 0 AND flagged = 1 "
                    f"AND binary_rel IS NOT NULL AND companion_rel IN ({marks})", batch):
                found.setdefault(companion, binary)
    return found


def _derive_round(vault: Path, conn: sqlite3.Connection, view, paths: Iterable[str], selected: Basis, *,
                  reading: list[str] | None = None) -> _Round:
    """Derive the rows of each page that ``paths`` names or changes, from the pinned store snapshot ``view``.

    The caller pins ``view`` (`vault_store.read.pinned`), so every page and binary that the store owns is read from
    it. Two companions that bind one original are read together: each page whose row names an original that a
    read page names is read too, and each of them gets a flagged unknown row. It writes nothing. Raises
    `_Displaced` for a displaced page, and a class in `RACES` for a race or a read failure; ``reading`` then holds
    the page being classified, as the rebuild's does.
    """
    reading = [] if reading is None else reading
    paths = tuple(dict.fromkeys(paths))
    resolved_root = vault.resolve()
    read_pages: dict[str, PageFacts] = {}
    gone: dict[str, str | None] = {}  # each page that is no longer there, with the original that its row named
    placements = trash_metadata.PlacementCensus(vault)
    recorded = Recorded(vault)
    pending = {rel for rel in paths if rel.lower().endswith(".md")} | _rows_naming(conn, paths)
    while pending:
        prior = _published_binaries(conn, pending)
        bodies = view.bodies(sorted(rel for rel in pending if not _skipped(rel)))
        for rel in sorted(pending):
            data = bodies.get(rel)
            reading[:] = [rel]
            facts = PageFacts() if data is None or _skipped(rel) else classify(
                vault, rel, data, selected=selected, placements=placements, recorded=recorded, prior_binary=prior.get(rel),
                resolved_root=resolved_root)
            if facts.displaced is not None:
                raise _Displaced(rel)
            read_pages[rel] = facts
            if data is None:
                gone[rel] = prior.get(rel)
        reading.clear()
        named = {facts.binding.binary_rel for rel in pending if (facts := read_pages[rel]).binding is not None}
        named.update(prior.values())
        pending = _rows_naming(conn, named) - read_pages.keys()
    placements.require_current()
    # A page that is gone in the round in which a broken one appears was moved: the broken one keeps its original, so
    # that a later rebuild still knows it. Under another file name, only a page that was broken before and
    # that no file name accounts for proves the move.
    moved = {rel: next((binary for binary in sorted(filter(None, gone.values()))
                        if _name_key(binary) in recorded.originals_named(rel)), None)
             for rel, _why in recorded.unbound} if gone else {}
    if lost := sorted({recorded.rows[rel] for rel in gone.keys() & recorded.rows.keys()} - set(moved.values())):
        moved = {rel: binary or lost[0] for rel, binary in moved.items()}
    for rel, reason in recorded.unbound:
        if binary := moved.get(rel):
            read_pages[rel] = PageFacts(side=_unknown(rel, ValueError(reason), flagged=True, binary_rel=binary))
    filings: dict[str, list[str]] = defaultdict(list)
    for rel, facts in read_pages.items():
        if facts.binding is not None:
            filings[facts.binding.binary_rel].append(rel)
    bindings, sides = [], []
    for rel, facts in sorted(read_pages.items()):
        binding, side = facts.binding, facts.side
        if binding is not None and len(filings[binding.binary_rel]) > 1:
            binding, side = None, _unknown(rel, ValueError("canonical companions disagree about one filing"),
                                           flagged=True, binary_rel=facts.binding.binary_rel)
        if binding is not None:
            bindings.append(binding)
        if side is not None:
            sides.append(side)
    return _Round(tuple(sorted(set(paths) | read_pages.keys())), tuple(sorted(read_pages)), tuple(bindings),
                  tuple(sides))


def _side_values(row: SideRow) -> tuple:
    return (row.companion_rel, int(row.counted), int(row.flagged), int(row.displaced), row.object, row.version,
            row.sha256, row.size, row.reference, row.binary_rel, int(row.owned), row.reason, int(row.names_reference))


def _put_sides(conn: sqlite3.Connection, rows: Iterable[SideRow], *, table: str = "media_reference_rows") -> None:
    conn.executemany(f"INSERT OR REPLACE INTO {table} ({_SIDE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (_side_values(row) for row in rows))


def _new_versions(derived: _Round) -> dict[media_version_counts.Key, list[media_version_counts.Fact]]:
    facts: dict[media_version_counts.Key, list[media_version_counts.Fact]] = defaultdict(list)
    for binding in derived.bindings:
        if binding.reference is not None:
            named = json.loads(binding.reference)
            facts[named["object"], named["version"]].append(
                (media_version_counts.BINDING, binding.companion_rel, binding.size, binding.sha256, binding.reference),
            )
    for side in derived.sides:
        if side.counted:
            facts[side.object, side.version].append(
                (media_version_counts.SIDE, side.companion_rel, side.size, side.sha256, side.reference),
            )
    return facts


def _affected_bindings(conn: sqlite3.Connection, paths: tuple[str, ...]) -> tuple[Binding, ...]:
    """Seek to both spellings of each affected binding and merge them by their primary key."""
    bindings: dict[str, Binding] = {}
    for start in range(0, len(paths), REPLAY_ROWS):
        batch = paths[start:start + REPLAY_ROWS]
        marks = ",".join("?" for _ in batch)
        for row in conn.execute(
            f"SELECT {_BINDING_COLUMNS} FROM media_bindings WHERE companion_rel IN ({marks}) "
            "UNION ALL "
            f"SELECT {_BINDING_COLUMNS} FROM media_bindings WHERE binary_rel IN ({marks})",
            batch * 2,
        ):
            bindings[row[0]] = Binding(*row[:6], bool(row[6]), row[7])
    return tuple(bindings.values())


def _removed_versions(conn: sqlite3.Connection, derived: _Round, bindings: Iterable[Binding]
                      ) -> dict[media_version_counts.Key, list[media_version_counts.Fact]]:
    """Read only the facts that the delta replaces."""
    facts: dict[media_version_counts.Key, list[media_version_counts.Fact]] = defaultdict(list)
    for binding in bindings:
        if binding.reference is not None:
            named = json.loads(binding.reference)
            facts[named["object"], named["version"]].append(
                (media_version_counts.BINDING, binding.companion_rel, binding.size, binding.sha256, binding.reference),
            )
    for start in range(0, len(derived.companions), REPLAY_ROWS):
        batch = derived.companions[start:start + REPLAY_ROWS]
        marks = ",".join("?" for _ in batch)
        for rel, obj, version, size, digest, reference in conn.execute(
            "SELECT companion_rel, object, version, size, sha256, reference FROM media_reference_rows "
            f"WHERE companion_rel IN ({marks}) AND counted = 1", batch,
        ):
            facts[obj, version].append((media_version_counts.SIDE, rel, size, digest, reference))
    return facts


@dataclass(frozen=True, slots=True)
class _VersionEdit:
    counts: media_version_counts.Changes
    before: Figure | None
    after: Figure | None

    @property
    def bytes(self) -> int:
        return (self.after.size if self.after else 0) - (self.before.size if self.before else 0)

    @property
    def conflicts(self) -> int:
        return int(self.after is not None and self.after.conflict) - int(self.before is not None and self.before.conflict)


def _version_edits(conn: sqlite3.Connection, removed: dict[media_version_counts.Key, list[media_version_counts.Fact]],
                   added: dict[media_version_counts.Key, list[media_version_counts.Fact]],
                   ) -> dict[media_version_counts.Key, _VersionEdit]:
    edits = {}
    for key in removed.keys() | added.keys():
        counts = media_version_counts.changes(removed.get(key, ()), added.get(key, ()))
        before = media_version_counts.figure(conn, key)
        edits[key] = _VersionEdit(counts, before, media_version_counts.revised(conn, key, counts, before))
    return edits


def _conflict_witness(conn: sqlite3.Connection, key: media_version_counts.Key, *,
                      removed_paths: set[str] | None = None, removed_sides: set[str] | None = None) -> str | None:
    """Seek to one surviving witness. At most the paths in the suffix can be skipped."""
    paths = set() if removed_paths is None else removed_paths
    sides = set() if removed_sides is None else removed_sides
    bindings = conn.execute(
        "SELECT companion_rel, binary_rel FROM media_bindings WHERE reference IS NOT NULL "
        "AND json_extract(reference, '$.object') = ? AND json_extract(reference, '$.version') = ?",
        key,
    )
    bound = next((row[0] for row in bindings if row[0] not in paths and row[1] not in paths), None)
    if bound is not None:
        return bound
    side_rows = conn.execute(
        "SELECT companion_rel FROM media_reference_rows WHERE counted = 1 AND object = ? AND version = ?", key,
    )
    return next((row[0] for row in side_rows if row[0] not in sides), None)


def _stamp_total(conn: sqlite3.Connection, stamp: TotalStamp, side: int | None,
                 edits: dict[media_version_counts.Key, _VersionEdit], state: Checkpoint) -> None:
    used, conflicts = stamp.used_bytes, stamp.conflicts
    for key, edit in edits.items():
        used += edit.bytes
        conflicts += edit.conflicts
        witness = _conflict_witness(conn, key) if edit.after is not None and edit.after.conflict else None
        if edit.after is not None and edit.after.conflict and witness is None:
            raise sqlite3.IntegrityError("a conflicting media version has no published witness")
        media_version_counts.publish(conn, key, edit.counts, edit.after, witness)
    _put_total(conn, state, side, used, conflicts)


def _put_round_bindings(conn: sqlite3.Connection, bindings: tuple[Binding, ...],
                        previous: dict[str, Binding]) -> None:
    """Keep indexes on unchanged filing fields out of the replay write."""
    changed, rehashed, replaced, retained = [], [], [], []
    for binding in bindings:
        old = previous.get(binding.binary_rel)
        if old is None or (old.companion_rel, old.object_key, old.sha256, old.size, old.resident_only) != (
                binding.companion_rel, binding.object_key, binding.sha256, binding.size, binding.resident_only):
            replaced.append(binding)
            continue
        retained.append(binding)
        if old.reference != binding.reference:
            changed.append((binding.companion_hash, binding.reference, binding.binary_rel))
        elif old.companion_hash != binding.companion_hash:
            rehashed.append((binding.companion_hash, binding.binary_rel))
    conn.executemany("UPDATE media_bindings SET companion_hash = ?, reference = ? WHERE binary_rel = ?", changed)
    conn.executemany("UPDATE media_bindings SET companion_hash = ? WHERE binary_rel = ?", rehashed)
    _put(conn, replaced)
    _put_policy_filings(conn, retained)


def _write_round(conn: sqlite3.Connection, derived: _Round, previous_bindings: tuple[Binding, ...]) -> None:
    retained = {(binding.binary_rel, binding.companion_rel) for binding in derived.bindings}
    conn.executemany(
        "DELETE FROM media_bindings WHERE binary_rel = ?",
        ((binding.binary_rel,) for binding in previous_bindings
         if (binding.binary_rel, binding.companion_rel) not in retained),
    )
    unread_policy = [binding.binary_rel for binding in derived.bindings if binding.policy_refs is None]
    if unread_policy:
        conn.execute("DELETE FROM media_policy_filings WHERE binary_rel IN (SELECT value FROM json_each(?))",
                     (json.dumps(unread_policy),))
    _put_round_bindings(conn, derived.bindings, {binding.binary_rel: binding for binding in previous_bindings})
    surviving_sides = {side.companion_rel for side in derived.sides}
    gone = [companion for companion in derived.companions if companion not in surviving_sides]
    if gone:
        conn.execute("DELETE FROM media_reference_rows WHERE companion_rel IN (SELECT value FROM json_each(?))",
                     (json.dumps(gone),))
    _put_sides(conn, derived.sides)
    if derived.bindings:
        coalesce_cache(conn, (key for binding in derived.bindings for key in (binding.binary_rel, binding.object_key)),
                       aliases=False)


def _publish(conn: sqlite3.Connection, before: Checkpoint, state: Checkpoint, reached: AuditRow) -> None:
    """Record a publication's checkpoint and the row it reached; the side table keeps step only if it was in step."""
    _record(conn, state)
    _put_meta(conn, _IDENTITY, asdict(reached))
    conn.execute("DELETE FROM meta WHERE key = ?", (_STALLED,))  # the follow passed the row it lagged at
    if side_generation(conn) == before.generation:
        _put_meta(conn, _SIDE, state.generation)


def _still(vault: Path, row: AuditRow) -> bool:
    """Whether the store's trail still holds ``row`` at its position; the head may have moved past it."""
    with _source_snapshot(vault) as (view, source):
        return _audit_row(view.connection, row.seq, source) == row


def follow(vault: Path, *, batch: int = PUBLISH_ROWS) -> Followed:
    """Replay one round of at most ``batch`` audit rows in store mode, and publish it in one ledger transaction.

    It leaves a projection that is not complete, records another policy or no audit position alone, for a
    rebuild (state REBUILD). It withdraws on a restore, a broken trail or a row without a path. A displaced page
    withdraws too (D7). A race or a read failure leaves the projection lagging (LAGGING) and names its cause.
    """
    from .vault_store import mode, read

    vault = Path(vault).resolve()
    ledger = _ledger(vault, create=False)
    if not ledger.path.exists() or not mode.store_mode_for_reads(vault):
        return Followed(REBUILD, reason="the projection follows only a vault in store mode")
    with closing(ledger._connect(readonly=True)) as conn, ledger_snapshot(conn):
        before, identity = checkpoint(conn), _identity(conn)
        side, has_side, stamp = side_generation(conn), _side_table(conn), _total_stamp(conn)
    expected = before, identity, side, stamp
    if not before.complete or before.seq is None or before.policy != policy_key(vault):
        return Followed(REBUILD, reason="the projection needs a rebuild")
    # An out-of-step side generation means an older package wrote the projection (design D6).
    if has_side and side != before.generation:
        return Followed(REBUILD, reason="the side table is out of step with the projection")
    # A configured allowance needs the exact stamped total; a stale or missing one stops the follow (D1).
    if _needs_total(vault) and not (stamp is not None and stamp.checkpoint == before and stamp.side == side):
        return Followed(REBUILD, reason="the running total is missing or stale")
    with _source_snapshot(vault) as (view, source):
        head = _head(view)
        if before.seq > head or before.revision is None or before.revision > view.revision:
            withdraw(vault)
            return Followed(REBUILD, reason="the store is behind the projection")
        if identity is None or identity.seq != before.seq or _audit_row(view.connection, before.seq, source) != identity:
            withdraw(vault)
            return Followed(REBUILD, reason="the audit trail no longer holds the row that the projection followed")
        if before.seq == head:
            return Followed(HEAD, head, 0)
        rows = view.connection.execute(
            "SELECT seq, revision, at, path, from_path FROM store_audit WHERE seq > ? ORDER BY seq LIMIT ?",
            (before.seq, min(batch, PUBLISH_ROWS))).fetchall()
        if any(row[3] is None for row in rows):
            withdraw(vault)
            return Followed(REBUILD, reason="a migration or a rollback replaced the store's pages")
        reached = AuditRow(*rows[-1][:4], *source)
        paths = tuple({path for row in rows for path in row[3:] if path is not None})
        reading: list[str] = []
        try:
            with read.pinned(vault, view), closing(ledger._connect(readonly=True)) as conn, ledger_snapshot(conn):
                if (checkpoint(conn), _identity(conn), side_generation(conn), _total_stamp(conn)) != expected:
                    return Followed(RACED, before.seq, head - before.seq, "another writer moved the projection")
                derived = _derive_round(vault, conn, view, paths, basis(vault), reading=reading)
                previous = _affected_bindings(conn, derived.paths)
                edits = (_version_edits(conn, _removed_versions(conn, derived, previous), _new_versions(derived))
                         if stamp is not None and stamp.checkpoint == before and stamp.side == side else None)
        except _Displaced as error:
            log.info("media binding follow met a displaced page %s; the projection waits for a rebuild", error.path)
            withdraw(vault)
            return Followed(REBUILD, reason="a page away from its original changed")
        except RACES as error:
            return _lagging(ledger, identity, head, error, reading[0] if reading else VAULT_STORE)
        cause: str | None = MEDIA_LEDGER  # what a publication error names: the ledger, unless a re-check below raises
        try:
            with _publication_connection(ledger) as conn:
                if conn is None:
                    return Followed(LAGGING, before.seq, head - before.seq, "the media ledger is busy")
                with _store_publication(vault), conn:
                    if not _try_ledger_writer(conn):
                        return Followed(LAGGING, before.seq, head - before.seq, "the media ledger is busy")
                    if (checkpoint(conn), _identity(conn), side_generation(conn), _total_stamp(conn)) != expected:
                        return Followed(RACED, before.seq, head - before.seq, "another writer moved the projection")
                    # The configuration and the store's trail were read before this round; one that fails now is a
                    # race that the next round meets before it publishes, so it names nothing.
                    cause = None
                    if policy_key(vault) != before.policy or not _still(vault, reached):
                        return Followed(RACED, before.seq, head - before.seq, "another writer moved the projection")
                    cause = MEDIA_LEDGER
                    _write_round(conn, derived, previous)
                    state = replace(before, generation=before.generation + 1, revision=view.revision,
                                    seq=reached.seq)
                    _publish(conn, before, state, reached)
                    if edits is not None:
                        _stamp_total(conn, stamp, state.generation if side == before.generation else side, edits,
                                     state)
        except (*RACES, ValueError) as error:
            # The round's transaction rolled back, so the projection keeps its checkpoint and lags (D7). The round's
            # pages were read; the ledger refused their rows (a `ValueError` is the cache coalescer's), so it is named.
            return _lagging(ledger, identity, head, error, cause)
        return Followed(ADVANCED if reached.seq < head else HEAD, reached.seq, head - reached.seq)


def _lagging(ledger, identity: AuditRow, head: int, error: BaseException, where: str | None) -> Followed:
    """A follow round that cannot advance: name its cause, count the pass, and say whether the stall now stands.

    The cause is the file that the error names, else ``where``: the page being read, VAULT_STORE when the read failed
    outside any page, or MEDIA_LEDGER when the ledger refused the publication. It never names the round's other pages,
    which are not at fault.
    """
    reason = _reason(error)
    where = getattr(error, "path", None) or where
    log.info("media binding follow lags at %s: %s", where or VAULT_STORE, reason)
    named = [(where or VAULT_STORE, reason)]
    stalled = _note_lag(ledger, identity, named)
    if stalled:
        log.warning("media binding follow is stuck at audit row %s; the media allowance is unknown until this is "
                    "fixed: %s", identity.seq, "; ".join(f"{path}: {cause}" for path, cause in stalled))
    return Followed(LAGGING, identity.seq, head - identity.seq, reason if where is None else f"{where}: {reason}",
                    stalled)


def follow_store(vault: Path, *, batch: int = PUBLISH_ROWS) -> bool:
    """Replay one bounded audit suffix in store mode; True when the projection reached the head it read."""
    return follow(vault, batch=batch).state == HEAD


def follow_until(vault: Path, *, lag: int = 0, rounds: int | None = None) -> Followed:
    """Follow round after round until the projection lags the head by at most ``lag`` rows.

    It stops at a round that cannot advance, and after ``rounds`` rounds when given. A round that lost its race to
    another writer of the projection follows again within those rounds; without a bound it ends the pass.
    ``recover`` passes none, and follows to the head that it read when it started: rows that land meanwhile are the
    next pass's.
    """
    from .vault_store import read

    with read.snapshot(Path(vault).resolve(), join_request=False, holder=_SNAPSHOT_HOLDER) as view:
        target = _head(view)
    count = 0
    while True:
        foreground_priority.check_stopped()
        followed = follow(vault)
        count += 1
        if followed.state == RACED and rounds is not None and count < rounds:
            continue
        if followed.state not in (ADVANCED, HEAD) or followed.lag is None:
            return followed
        if followed.lag <= lag or (followed.reached is not None and followed.reached >= target):
            return followed
        if rounds is not None and count >= rounds:
            return followed


def _pages(
    vault: Path, *, join_request: bool = False, headers_only: bool = False,
    changed: Callable[[str, str], None] | None = None, name_suffix: str | None = None,
):
    """Every canonical page under the managed root. A census reads a fresh snapshot; a request may join its own.

    `name_suffix` limits the walk to pages whose path ends with it: a store-mode vault selects them by path
    and a file-mode walk reads only their bytes, so a caller that wants one family of pages reads no other.

    A disk walk refuses a tree that changes while it reads it, unless the caller passes `changed`: then
    a page added or removed elsewhere is no failure, and a page that is replaced, removed or edited while
    the walk reads it is read once more after the walk, and so is a page that a save gave a second name for a
    moment. A page that is gone by then is no page. A page that changes again during that read, and a folder
    that left during the walk, go to `changed` with their path and kind ("file" or "directory") instead of
    being yielded; the folder's pages may sit under another name now. Each page it yields was
    confirmed unchanged after its read. Either way the walk refuses a page it cannot read safely, such as a
    linked file or folder, rather than leave it out.
    """
    from contextlib import nullcontext

    from .governance import trusted_views
    from .kbdir import managed_join, managed_root_rel
    from .runtime_resources import SEMANTIC_SOURCE_MAX_BYTES
    from .vault_store import mode, read

    with (read.snapshot(vault, join_request=join_request) if mode.store_mode_for_reads(vault)
          else nullcontext(None)) as view:
        if view is not None:
            # Authoritative store pages include companions not projected to disk yet.
            # One streaming query avoids a body lookup per companion in a large archive.
            prefix = managed_join("")
            # `substr` with a negative start reads the path's tail, so the body of a page that is not wanted is never read.
            tail = "" if name_suffix is None else " AND substr(path, ?) = ?"
            parameters = (prefix, prefix + "\U0010ffff", *(() if name_suffix is None else (-len(name_suffix), name_suffix)))
            pages = trusted_views.source(view.connection, "store_pages")
            yield from view.connection.execute(
                f"SELECT path, body FROM {pages} WHERE path >= ? AND path < ?{tail} ORDER BY path", parameters)  # noqa: S608
            return  # Every ordinary companion is a store-owned page; disk is only its projection.
        flagged: dict[str, str] = {}  # each entry the walk saw change, with its kind, in walk order

        def is_page(rel: str) -> bool:
            return rel.lower().endswith(".md") and (name_suffix is None or rel.endswith(name_suffix))

        with reserved_paths.open_generic_tree(
            vault, managed_root_rel(), require_complete=True,
            select=lambda candidates: (rel for rel, kind in candidates if kind == "file" and is_page(rel)),
            markdown_header_limit=SEMANTIC_SOURCE_MAX_BYTES if headers_only else None,
            entry_changed=None if changed is None else (
                lambda relative, kind: flagged.setdefault(managed_join(relative), kind)
            ),
        ) as entries:
            if changed is None:
                for entry in entries:
                    rel = managed_join(entry.relative_path)
                    if not read.serves(vault, rel):
                        if not headers_only:
                            # The walk found this spelling on disk, so open exactly it.
                            yield rel, reserved_paths.read_generic_bytes(vault, rel, physical=True).data
                        elif entry.markdown is None:
                            raise ValueError("a companion header cannot be read")
                        else:
                            yield rel, entry.markdown
                return
            # Each page waits until the walk moves on, which rechecks it, so the caller never takes a stale read.
            waiting: tuple[str, bytes] | None = None
            for entry in entries:
                if waiting is not None and waiting[0] not in flagged:
                    yield waiting
                rel = managed_join(entry.relative_path)
                waiting = None
                if not read.serves(vault, rel):
                    if entry.markdown is None:
                        raise ValueError("a page cannot be read")
                    waiting = (rel, entry.markdown)
            if waiting is not None and waiting[0] not in flagged:
                yield waiting
        for rel, kind in flagged.items():
            if kind == "directory":
                changed(rel, kind)
                continue
            if read.serves(vault, rel):
                continue
            page = is_page(rel)
            try:
                with reserved_paths.open_generic_binary(vault, rel, physical=True) as source:
                    data = source.stream.read() if page else b""
            except reserved_paths.ReservedPathLeafError as error:
                if error.code == "RESERVED_PATH":
                    # It kept the second name that the walk saw: the walk's own refusal of a linked file.
                    raise reserved_paths.ReservedPathLeafError("UNSAFE_PATH") from error
                if error.code not in reserved_paths.CHANGE_CODES:
                    raise
                if error.code == "IDENTITY_CHANGED" and page:
                    changed(rel, kind)  # it changed again while it was read
                continue  # a page that left is no page, and a photo is counted through its page
            if page:
                yield rel, data


def _store_bindings(vault: Path) -> Iterator[tuple[str | None, tuple[str, ...]]]:
    """Read canonical stored-object and replica names, including retired and moved companions."""
    from .vault import parse_frontmatter

    with closing(_pages(vault, headers_only=True)) as pages:
        for _path, data in pages:
            fields = parse_frontmatter(data.decode("utf-8"), custody=True)[0]
            primary = None
            if "stored_object" in fields:
                pointer = originals.stored_reference(fields["stored_object"])
                if pointer is None:
                    raise ValueError("a stored original reference cannot be read")
                primary = pointer.store
            replicas = fields.get("replicas", [])
            if not isinstance(replicas, list):
                raise ValueError("a replica list cannot be read")
            stores = []
            for raw in replicas:
                replica = originals.stored_reference(raw)
                if replica is None:
                    raise ValueError("a replica reference cannot be read")
                stores.append(replica.store)
            yield primary, tuple(stores)


def store_role_conflict(vault: Path, selected: str, target: str) -> str | None:
    with closing(_store_bindings(vault)) as bindings:
        for primary, replicas in bindings:
            if target != selected and primary == selected:
                return "the selected store still serves a stored original"
            if target in replicas:
                return "the requested store already holds a replica"
    return None


def store_is_bound(vault: Path, name: str) -> bool:
    with closing(_store_bindings(vault)) as bindings:
        return any(name == primary or name in replicas for primary, replicas in bindings)


def source_checkpoint(vault: Path) -> tuple[int | None, int | None]:
    from .vault_store import mode, read

    if not mode.store_mode_for_reads(vault):
        return None, None
    with read.snapshot(vault, join_request=False, holder=_SNAPSHOT_HOLDER) as view:
        return view.revision, view.connection.execute("SELECT COALESCE(MAX(seq), 0) FROM store_audit").fetchone()[0]


@contextmanager
def ledger_snapshot(conn: sqlite3.Connection) -> Iterator[None]:
    """Pin a reader across a table swap and reuse a caller's existing transaction."""
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN")
    try:
        yield
    finally:
        conn.rollback()


def current(vault: Path, conn: sqlite3.Connection, *, kind: str = EVICTION) -> bool:
    """Check the source frontier under the caller's canonical guard before using object facts.

    In store mode the frontier is the audit head (design D8), and ``kind`` adds what its caller needs: EVICTION no
    flagged unknown row, ALLOWANCE a side table in step with the checkpoint, CANDIDATES (the offload scan's rows,
    which it reads beside the flagged pages) that side table without the owner total, and CURSOR (for `recover` and
    upload admission) that side table and the followed row's identity, without the head. In file mode it is
    unchanged.
    """
    from . import freshness
    from .vault_store import mode

    with ledger_snapshot(conn):
        state = checkpoint(conn)
        if not mode.store_mode_for_reads(vault):
            return (state.complete and not freshness.external_pending(vault) and state.policy == policy_key(vault)
                    and (state.revision, state.seq) == source_checkpoint(vault))
        if not state.complete or state.seq is None or state.policy != policy_key(vault):
            return False
        identity = _identity(conn)
        if identity is None or identity.seq != state.seq:
            return False
        if kind in (ALLOWANCE, CURSOR, CANDIDATES):
            side = side_generation(conn)
            if side != state.generation:
                return False
            # A configured allowance needs the running total written by exactly this projection (D1, D8).
            if kind != CANDIDATES and _needs_total(vault) and not _total_matches(conn, state, side):
                return False
        if kind == EVICTION and flagged_pages(conn, limit=1):
            return False
        with _source_snapshot(vault) as (view, source):
            if _audit_row(view.connection, state.seq, source) != identity:
                return False
            return kind == CURSOR or _head(view) == state.seq


def external_change(vault: Path) -> None:
    """Fence an observed outside edit before its existing watcher debounce. In store mode the trail names it (D7)."""
    from .vault_store import mode

    if mode.store_mode_for_reads(vault):
        return
    ledger = _ledger(vault, create=False)
    if ledger.path.exists() and _tracks_bindings(vault, ledger):
        withdraw(vault)


def repair_paths(vault: Path, paths: Iterable[str]) -> None:
    """Repair exact receipt paths; an incomplete inventory still needs its background census.

    It never raises into the custody seam (D7): an error here costs only this optional projection. In store mode
    the follow replays the trail; in file mode a failed derivation withdraws completeness.
    """
    active = _operation.get()
    if active is not None and active.vault == Path(vault).resolve():
        active.paths.update(paths)
        return  # The operation's own index receipts join its one delta instead of withdrawing again.
    try:
        ledger = _ledger(vault, create=False)
        if not ledger.path.exists() or not _tracks_bindings(vault, ledger):
            return
        from .vault_store import mode

        if mode.store_mode_for_reads(vault):
            follow(vault)
            return
    except Exception:  # noqa: BLE001 - a follow that fails lags; the next follow replays the same rows
        log.warning("physical binding follow failed; the next follow replays the rows", exc_info=True)
        return
    try:
        _repair_files(vault, ledger, paths)
    except Exception:  # noqa: BLE001 - derived failure must not fail the custody seam
        log.warning("physical binding repair failed; background recovery will rebuild", exc_info=True)
        try:
            withdraw(vault)
        except Exception:  # noqa: BLE001 - a ledger that cannot record the withdrawal keeps its old generation
            log.warning("physical binding withdrawal failed", exc_info=True)


def _repair_files(vault: Path, ledger, paths: Iterable[str]) -> None:
    with closing(ledger._connect(readonly=True)) as conn:
        before = checkpoint(conn)
    try:
        placement = basis(vault)
    except (OSError, ValueError, RecursionError):
        if before.complete:
            withdraw(vault)
        return
    delta = prepare_delta(vault, paths, selected=placement)
    with closing(ledger._connect(readonly=True)) as conn:
        selected = []
        refs = (", p.refs AS policy_refs FROM media_bindings b LEFT JOIN media_policy_filings p "
                "ON p.binary_rel = b.binary_rel AND p.companion_hash = b.companion_hash"
                if placement.policy_projection and _has_policy_projection(conn) else " FROM media_bindings b")
        for start in range(0, len(delta.paths), 256):
            batch = delta.paths[start:start + 256]
            placeholders = ",".join("?" for _ in batch)
            selected.extend(Binding(**dict(row)) for row in conn.execute(
                f"SELECT b.*{refs} WHERE b.companion_rel IN ({placeholders})", batch))
        if sorted(selected, key=lambda item: item.binary_rel) == sorted(delta.bindings, key=lambda item: item.binary_rel):
            return
    withdrawn = withdraw(vault)
    if withdrawn == before:
        apply_delta(vault, delta.paths, delta.bindings, expected=before)


def rebuild(vault: Path, *, drain: DrainSnapshot | None = None) -> bool | None:
    """A startup/background census; no request or pin admission calls this walk.

    True when it publishes a complete projection. None when a write, an outside change or a configuration change
    raced it: it publishes nothing and leaves the checkpoint as the race left it. In store mode a follow round that
    publishes meanwhile is no race (`_followed_since`). False when it failed: it then
    withdraws completeness, which moves the generation, and records the failure in the media ledger (D4).
    A drain keeps the rebuilt census open to find displaced originals whose physical object has no binding.
    """
    from filelock import FileLock, Timeout

    from . import foreground_priority, private_state
    from .vault_store import mode

    vault = Path(vault).resolve()
    ledger = _ledger(vault)
    if mode.store_mode_for_reads(vault):
        lock = FileLock(private_state.store(vault, "media-binding-rebuild") / "flight.lock", timeout=0)
        try:
            flight = lock.acquire()
        except Timeout:
            return None
        with flight, foreground_priority.bulk():
            return _rebuild_store(vault, ledger, drain=drain)
    published = _rebuild_files(vault, ledger, drain=drain)
    if published is False:
        _record_failure(vault, ())
    return published


def _rebuild_files(vault: Path, ledger, *, drain: DrainSnapshot | None = None) -> bool | None:
    from .writer_lease import get_manager

    # Starting mid-publication could scan half a compound move and later bless it.
    with get_manager().consistency_guard(vault, operation="media_binding_census_start", holder_kind="background"):
        with closing(ledger._connect(readonly=True)) as conn:
            before = checkpoint(conn)
        source = source_checkpoint(vault)
        policy = policy_key(vault)
        selected = basis(vault)
    # A separate SQLite transaction permits streaming the census without holding the
    # canonical writer. A changed generation discards it before publication.
    with (closing(ledger._connect()) if drain is None else nullcontext(drain.connection)) as conn:
        conn.execute("CREATE TEMP TABLE binding_census AS "
                     "SELECT *, CAST(NULL AS TEXT) AS policy_refs FROM media_bindings WHERE 0")
        conn.execute("CREATE INDEX temp.binding_census_companion ON binding_census(companion_rel)")
        conn.execute("CREATE TEMP TABLE displaced_census AS SELECT * FROM binding_census WHERE 0")
        placements = trash_metadata.PlacementCensus(vault)
        try:
            displaced: list[tuple[originals.DisplacedReference, Binding]] = []
            recorded = Recorded(vault)
            for rel, data in _pages(vault):
                foreground_priority.check_stopped()
                try:
                    binding = from_page(vault, rel, data, selected=selected, placements=placements, include_retired=True)
                except originals.DisplacedReference as error:
                    # A page away from its original, as a confined move leaves one, counts once the ledger confirms it.
                    found = from_page(vault, rel, data, selected=selected, placements=placements,
                                      include_retired=True, displaced=True)
                    if found is not None:
                        displaced.append((error, found))
                    continue
                except (ValueError, RecursionError) as error:
                    if not recorded.leaves_out(rel, data, error):
                        raise
                    continue
                if binding is not None:
                    conn.execute("INSERT INTO binding_census VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                 (*_binding_values(binding), binding.policy_refs))
            _confirm_displaced(vault, conn, displaced, drain=drain)
            _retire_census(vault, conn, placements)
            _fill_displaced(conn)  # A retired filing that a confirmed page still names stays counted.
            # An extant damaged companion cannot erase a previously acquired witness.
            # Only canonical absence proves release; a replacement binding is already in the census.
            for row in conn.execute("SELECT DISTINCT b.companion_rel FROM media_bindings b "
                                    "WHERE NOT EXISTS(SELECT 1 FROM binding_census n "
                                    "WHERE n.companion_rel = b.companion_rel AND n.binary_rel = b.binary_rel) "
                                    "AND NOT EXISTS(SELECT 1 FROM displaced_census d "
                                    "WHERE d.companion_rel = b.companion_rel AND d.binary_rel = b.binary_rel) "
                                    "AND NOT EXISTS(SELECT 1 FROM retired_census r "
                                    "WHERE r.companion_rel = b.companion_rel AND r.binary_rel = b.binary_rel)"):
                foreground_priority.check_stopped()
                try:
                    reserved_paths.read_generic_bytes(vault, row[0], physical=True)
                except reserved_paths.ReservedPathLeafError as error:
                    if error.code != "MISSING":
                        raise
                else:
                    raise ValueError(_LOST_BINDING)
            placements.require_current()
            conn.commit()
            from .media_store import _guard

            with _guard(vault, "media_binding_census_publish"):
                conn.execute("BEGIN IMMEDIATE")
                if checkpoint(conn) != before or source_checkpoint(vault) != source or policy_key(vault) != policy:
                    conn.rollback()
                    return None
                if conn.execute("SELECT 1 FROM binding_census GROUP BY binary_rel HAVING COUNT(*) > 1 LIMIT 1").fetchone():
                    raise ValueError("canonical companions disagree about one filing")
                conn.execute("DELETE FROM media_bindings")
                conn.execute(f"INSERT INTO media_bindings SELECT {_BINDING_COLUMNS} FROM binding_census")
                if selected.policy_projection:
                    conn.execute("INSERT INTO media_policy_filings SELECT binary_rel, companion_hash, policy_refs "
                                 "FROM binding_census WHERE policy_refs IS NOT NULL")
                coalesce_cache(conn)
                published = Checkpoint(before.generation + 1, True, *source, policy,
                                       policy_projection=selected.policy_projection)
                _record(conn, published)
                conn.execute("DELETE FROM meta WHERE key = ?", (_FAILED,))
                conn.commit()
                if drain is not None:
                    drain.checkpoint = published
                return True
        except (ValueError, UnicodeError, OSError, reserved_paths.ReservedPathLeafError, sqlite3.Error):
            conn.rollback()
    withdraw(vault)
    return False


def _copy_stage_rows(conn: sqlite3.Connection, statement: str, source: str, column: str,
                     *, start: str | int = "") -> None:
    """Copy staged rows by indexed key range and yield between ledger writes."""
    from . import foreground_priority

    after = start
    while keys := conn.execute(
        f"SELECT {column} FROM {source} WHERE {column} > ? ORDER BY {column} LIMIT ?",
        (after, _STAGE_ROWS),
    ).fetchall():
        last = keys[-1][0]
        foreground_priority.yield_in_bulk()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(statement, (after, last))
        after = last


def _fill_staged(conn: sqlite3.Connection) -> None:
    """Copy the committed census into the staged tables in bounded ledger transactions (D6).

    Each chunk commits and releases the writer slot, so interactive ledger writers are never queued behind
    the whole stage.
    """
    statements = (
        (f"INSERT INTO media_bindings_staged SELECT {_BINDING_COLUMNS} FROM binding_census "
         "WHERE binary_rel > ? AND binary_rel <= ?", "binding_census", "binary_rel"),
        ("INSERT INTO media_policy_filings_staged(binary_rel, companion_hash, refs) "
         "SELECT binary_rel, companion_hash, policy_refs FROM binding_census "
         "WHERE policy_refs IS NOT NULL AND binary_rel > ? AND binary_rel <= ?",
         "binding_census", "binary_rel"),
        (f"INSERT INTO media_reference_rows_staged ({_SIDE_COLUMNS}) SELECT {_SIDE_COLUMNS} FROM side_census "
         "WHERE companion_rel > ? AND companion_rel <= ?", "side_census", "companion_rel"),
    )
    for statement, source, column in statements:
        _copy_stage_rows(conn, statement, source, column)


def _stage_counts(conn: sqlite3.Connection) -> tuple[int, int]:
    with conn:
        conn.execute("BEGIN")
        total = media_version_counts.build(conn, "binding_census", "side_census", suffix="_census")
    for table in (media_version_counts.COUNTS, media_version_counts.FIGURES):
        _copy_stage_rows(
            conn,
            f"INSERT INTO {table}_staged SELECT * FROM {table}_census WHERE rowid > ? AND rowid <= ?",
            f"{table}_census",
            "rowid",
            start=0,
        )
        conn.execute(f"DROP TABLE {table}_census")
    return total


def _stage_cache(conn: sqlite3.Connection) -> None:
    """Fill the staged cache from the live cache, coalesced against the staged bindings (D6).

    Keep exact filing receipts separate from the physical rows. The journals catch new writes after the snapshot.
    """
    from .media_jobs import media_cache_columns

    # Build the coalesced rows in temp storage. The only writes to the ledger are the bounded copies.
    conn.execute("BEGIN")
    conn.execute("CREATE TEMP TABLE cache_merge AS "
                 "SELECT c.binary_rel AS previous, "
                 "CASE WHEN b.binary_rel IS NOT NULL AND c.sha256 = b.sha256 "
                 "AND (c.size IS NULL OR c.size = b.size) THEN b.object_key ELSE c.binary_rel END AS physical, "
                 "c.* FROM media_cache c LEFT JOIN media_bindings_staged b ON b.binary_rel = c.binary_rel")
    conn.execute(f"CREATE TEMP TABLE staged_cache_rows ({media_cache_columns()})")
    _create_witness_table(conn, "temp.staged_witness_rows", rowid=True)
    conn.execute(f"INSERT INTO staged_witness_rows SELECT {_WITNESS_COLUMNS} FROM {_CACHE_WITNESSES}")
    _create_witness_table(conn, "temp.staged_moved_witnesses", rowid=True)
    _create_witness_table(conn, "temp.new_moved_witnesses", rowid=True)
    _merge_staged_cache(conn)
    conn.commit()
    _copy_stage_rows(
        conn,
        "INSERT INTO media_cache_staged SELECT * FROM staged_cache_rows "
        "WHERE binary_rel > ? AND binary_rel <= ?",
        "staged_cache_rows",
        "binary_rel",
    )
    conn.execute("DROP TABLE staged_cache_rows")
    _copy_staged_witnesses(conn, "staged_witness_rows")
    conn.execute("DROP TABLE staged_witness_rows")
    _stage_moved_witnesses(conn)


def _merge_staged_cache(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT 1 FROM cache_merge GROUP BY physical "
                    "HAVING MIN(sha256) != MAX(sha256) OR MIN(size) != MAX(size) LIMIT 1").fetchone():
        raise ValueError("physical cache rows disagree about one original")
    _preserve_cache_witnesses(conn, "SELECT previous, reference, sha256 FROM cache_merge WHERE previous <> physical",
                              destination="new_moved_witnesses")
    _write_coalesced_cache(conn, "staged_cache_rows")
    conn.execute("DROP TABLE cache_merge")


def _read_dirty_cache(conn: sqlite3.Connection, dirty: list[str]) -> None:
    """Read all aliases of each affected group once, keeping the writes in temp storage."""
    from .media_jobs import media_cache_columns

    conn.execute("CREATE TEMP TABLE dirty_cache_groups (binary_rel TEXT PRIMARY KEY)")
    conn.executemany("INSERT INTO dirty_cache_groups VALUES (?)", ((key,) for key in dirty))
    conn.execute("INSERT OR IGNORE INTO dirty_cache_groups "
                 "SELECT b.object_key FROM dirty_cache_groups k "
                 "CROSS JOIN media_bindings_staged b ON b.binary_rel = k.binary_rel")
    conn.execute("CREATE TEMP TABLE dirty_cache_keys (binary_rel TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO dirty_cache_keys SELECT binary_rel FROM dirty_cache_groups UNION "
                 "SELECT b.binary_rel FROM dirty_cache_groups k "
                 "CROSS JOIN media_bindings_staged b ON b.object_key = k.binary_rel")
    conn.execute("DROP TABLE dirty_cache_groups")
    conn.execute("CREATE TEMP TABLE cache_merge AS "
                 "SELECT c.binary_rel AS previous, "
                 "CASE WHEN b.binary_rel IS NOT NULL AND c.sha256 = b.sha256 "
                 "AND (c.size IS NULL OR c.size = b.size) THEN b.object_key ELSE c.binary_rel END AS physical, "
                 "c.* FROM dirty_cache_keys k CROSS JOIN media_cache c USING(binary_rel) "
                 "LEFT JOIN media_bindings_staged b USING(binary_rel)")
    conn.execute(f"CREATE TEMP TABLE staged_cache_rows ({media_cache_columns()})")
    _merge_staged_cache(conn)


def _copy_staged_witnesses(conn: sqlite3.Connection, source: str) -> None:
    _copy_stage_rows(
        conn,
        f"INSERT OR IGNORE INTO {_CACHE_WITNESSES}_staged SELECT {_WITNESS_COLUMNS} FROM {source} "
        "WHERE rowid > ? AND rowid <= ?",
        source,
        "rowid",
        start=0,
    )


def _stage_moved_witnesses(conn: sqlite3.Connection) -> None:
    _copy_staged_witnesses(conn, "new_moved_witnesses")
    conn.execute("BEGIN")
    conn.execute(f"INSERT INTO staged_moved_witnesses SELECT {_WITNESS_COLUMNS} FROM new_moved_witnesses")
    conn.execute("DELETE FROM new_moved_witnesses")
    conn.commit()


def _replace_dirty_witnesses(conn: sqlite3.Connection) -> None:
    # The first snapshot can see a source cache row that a later writer removes. Only the already
    # durable exact tuple can survive that removal. A later durable insert goes through the journal.
    _copy_stage_rows(
        conn,
        f"DELETE FROM {_CACHE_WITNESSES}_staged WHERE ({_WITNESS_COLUMNS}) IN ("
        "SELECT w.binary_rel, w.reference, w.sha256 FROM dirty_cache_keys k "
        "CROSS JOIN staged_moved_witnesses w USING(binary_rel) "
        "WHERE k.binary_rel > ? AND k.binary_rel <= ? AND NOT EXISTS ("
        f"SELECT 1 FROM {_CACHE_WITNESSES} c WHERE c.binary_rel = w.binary_rel "
        "AND c.reference = w.reference AND c.sha256 = w.sha256))",
        "dirty_cache_keys",
        "binary_rel",
    )
    conn.execute("BEGIN")
    conn.execute("DELETE FROM staged_moved_witnesses WHERE binary_rel IN (SELECT binary_rel FROM dirty_cache_keys)")
    conn.commit()
    _stage_moved_witnesses(conn)


def _refresh_witness_journal(conn: sqlite3.Connection) -> bool:
    if not conn.execute(f"SELECT 1 FROM {_WITNESS_JOURNAL} LIMIT 1").fetchone():
        return False
    from . import foreground_priority

    foreground_priority.yield_in_bulk()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        last = conn.execute(f"SELECT MAX(rowid) FROM (SELECT rowid FROM {_WITNESS_JOURNAL} "
                            "ORDER BY rowid LIMIT ?)", (_STAGE_ROWS,)).fetchone()[0]
        conn.execute(f"INSERT OR IGNORE INTO {_CACHE_WITNESSES}_staged SELECT {_WITNESS_COLUMNS} "
                     f"FROM {_WITNESS_JOURNAL} WHERE rowid <= ?", (last,))
        conn.execute(f"DELETE FROM {_WITNESS_JOURNAL} WHERE rowid <= ?", (last,))
    return True


def _journal_refresh(conn: sqlite3.Connection, *, batches: int = 8) -> bool:
    """Catch up the stage and acknowledge only the cache revisions that it read."""
    for _pass in range(batches):
        receipts = _refresh_witness_journal(conn)
        with conn:
            conn.execute("BEGIN")
            changed = conn.execute(
                "SELECT j.binary_rel, j.revision, j.custody AND EXISTS("
                "SELECT 1 FROM cache_census_witnesses w WHERE w.binary_rel = j.binary_rel) AS invalid "
                "FROM media_cache_journal j ORDER BY j.binary_rel LIMIT ?", (_STAGE_ROWS,),
            ).fetchall()
            if not changed:
                if not receipts:
                    return True
                continue
            if any(row[2] for row in changed):
                return False
            _read_dirty_cache(conn, [row[0] for row in changed])
        _copy_stage_rows(
            conn,
            "DELETE FROM media_cache_staged WHERE binary_rel IN (SELECT binary_rel FROM dirty_cache_keys "
            "WHERE binary_rel > ? AND binary_rel <= ?)",
            "dirty_cache_keys",
            "binary_rel",
        )
        _copy_stage_rows(
            conn,
            "INSERT INTO media_cache_staged SELECT * FROM staged_cache_rows WHERE binary_rel > ? AND binary_rel <= ?",
            "staged_cache_rows",
            "binary_rel",
        )
        _replace_dirty_witnesses(conn)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany("DELETE FROM media_cache_journal WHERE binary_rel = ? AND revision = ?",
                             ((row[0], row[1]) for row in changed))
        conn.execute("DROP TABLE staged_cache_rows")
        conn.execute("DROP TABLE dirty_cache_keys")
    return True


def _publish_swap(conn: sqlite3.Connection) -> None:
    """Swap the tables by rename. SQLite keeps each policy table linked to its own bindings."""
    for live in _SWAP_TABLES:
        former = f"{live}_former"
        old = former if live in _FORMER_TABLES and not _has_table(conn, former) else f"{live}_retired"
        conn.execute(f"ALTER TABLE {live} RENAME TO {old}")
        conn.execute(f"ALTER TABLE {live}_staged RENAME TO {live}")


def _ledger_busy(error: sqlite3.OperationalError) -> bool:
    return getattr(error, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


@contextmanager
def _store_publication(vault: Path) -> Iterator[None]:
    """Writer authority for a projection publication in store mode, without the vault mutation boundary (D4).

    A save in store mode reaches the projection only through its audit row, and each publication re-checks its
    checkpoint, policy and followed audit row inside the ledger's BEGIN IMMEDIATE, so no save waits for it. Each
    reader that acts on the projection decides in one ledger transaction or re-checks in its own. File mode keeps
    the boundary: its installs withdraw and apply around the file change (`operation`, `begin_file_change`).
    """
    from .writer_lease import get_manager

    with get_manager().writer_authority_guard(vault_root=vault):
        yield


@contextmanager
def _publication_connection(ledger) -> Iterator[sqlite3.Connection | None]:
    """Open without the vault boundary. The initial WAL setup may also find a busy writer."""
    try:
        conn = ledger._connect(timeout=0)
    except sqlite3.OperationalError as error:
        if not _ledger_busy(error):
            raise
        yield None
        return
    with closing(conn):
        # A publication's commit, which holds the ledger's writer, must not inherit checkpoint work from a preceding
        # stage.
        conn.execute("PRAGMA wal_autocheckpoint=0")
        yield conn


def _try_ledger_writer(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as error:
        if _ledger_busy(error):
            return False
        raise
    return True


def _followed_since(conn: sqlite3.Connection, before: Checkpoint, outside: dict[str, SideRow]) -> Checkpoint | None:
    """The live checkpoint when only follow rounds can have moved it since ``before``, else None (D6).

    A follow keeps the projection complete under the same policy and only moves its audit position and store revision
    forward, so a rebuild may still publish at its snapshot's position and leave the next follow to replay the suffix.
    A withdrawal and a policy change fail this test. Another rebuild's publication is caught by the staging slot.
    """
    live = checkpoint(conn)
    if live == before:
        return live
    if not (before.complete and live.complete and live.generation > before.generation
            and (live.policy, live.policy_projection) == (before.policy, before.policy_projection)
            and None not in (before.seq, before.revision, live.seq, live.revision)
            and live.seq >= before.seq and live.revision >= before.revision):
        return None
    # The sweep's check moves the checkpoint as a follow does, so the rows that only it writes tell the two apart.
    return live if _outside_rows(conn) == outside else None


def _publish_staged(vault: Path, ledger, before: Checkpoint, outside: dict[str, SideRow], state: Checkpoint,
                    reached: AuditRow, used: int, conflicts: int) -> Checkpoint | bool | None:
    """Publish once, and return the checkpoint published. False means only cache rows arrived, so the same stage
    can catch them up. None means a race: something other than a follow moved the projection, or the policy, the
    audit row or the staging slot changed.
    """
    with _publication_connection(ledger) as conn:
        if conn is None:
            return None
        with _store_publication(vault), conn:
            if not _try_ledger_writer(conn):
                return None
            build = _meta(conn, _BUILD)
            live = _followed_since(conn, before, outside)
            if (live is None or policy_key(vault) != state.policy
                    or not _still(vault, reached) or not isinstance(build, dict)
                    or build.get("owner") != _PROCESS or build.get("generation") != state.generation
                    or any(_has_table(conn, f"{table}_retired") for table in _SWAP_TABLES)):
                return None
            if any(conn.execute(f"SELECT 1 FROM {journal} LIMIT 1").fetchone()
                   for journal in ("media_cache_journal", _WITNESS_JOURNAL)):
                return False
            # A follow that published meanwhile took the next generation, so this one goes past it: each checkpoint
            # names one publication. The position stays the snapshot's, which the next follow replays from.
            published = replace(state, generation=live.generation + 1)
            _stop_journal(conn)
            conn.execute("DROP TABLE media_cache_journal")
            conn.execute(f"DROP TABLE {_WITNESS_JOURNAL}")
            _publish_swap(conn)
            _record(conn, published)
            _put_meta(conn, _IDENTITY, asdict(reached))
            _put_meta(conn, _SIDE, published.generation)
            _put_total(conn, published, published.generation, used, conflicts)
            conn.execute("DELETE FROM meta WHERE key = ?", (_FAILED,))
            conn.execute("DELETE FROM meta WHERE key = ?", (_STALLED,))
            conn.execute("DELETE FROM meta WHERE key = ?", (_BUILD,))
    return published


def _reclaim_rows(conn: sqlite3.Connection, table: str, *, keep: bool = False, key: str = "rowid") -> None:
    from . import foreground_priority

    if not _has_table(conn, table):
        return
    while True:
        foreground_priority.yield_in_bulk()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(f"DELETE FROM {table} WHERE ({key}) IN "
                                f"(SELECT {key} FROM {table} LIMIT ?)", (_STAGE_ROWS,)).rowcount
        if rows < _STAGE_ROWS:
            break
    if not keep:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(f"DROP TABLE {table}")


def _reclaim_retired(ledger) -> None:
    """Empty the retired tables outside the boundary in bounded transactions, then drop the spent ones (D6).

    The `<table>_former` squat tables stay: their original index names keep an older package's initializer a
    no-op across every later swap. A reclaim that loses the writer slot finishes at the next build.
    """
    try:
        with closing(ledger._connect()) as conn:
            for live in _SWAP_TABLES:
                _reclaim_rows(conn, f"{live}_retired", key=_WITNESS_COLUMNS if live == _CACHE_WITNESSES else "rowid")
                _reclaim_rows(conn, f"{live}_former", keep=True)
    except sqlite3.Error as error:
        log.info("media binding reclaim of retired tables deferred to the next build: %s", _reason(error))


def _abort_build(ledger) -> bool:
    """Best-effort cleanup of the staging slot a failed or raced build leaves (D6)."""
    try:
        with closing(ledger._connect()) as conn:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                _stop_journal(conn)
                conn.execute("DELETE FROM meta WHERE key = ?", (_BUILD,))
            _reclaim_rows(conn, "media_cache_journal")
            _reclaim_rows(conn, _WITNESS_JOURNAL)
            for live in _SWAP_TABLES:
                _reclaim_rows(conn, f"{live}_staged", key=_WITNESS_COLUMNS if live == _CACHE_WITNESSES else "rowid")
    except (sqlite3.Error, OSError):
        return False
    return True


def _rebuild_store(vault: Path, ledger, *, drain: DrainSnapshot | None = None) -> bool | None:
    """Rebuild in store mode from one store snapshot, outside the boundary, and publish at its audit position (D6).

    Follow rounds that publish during the census do not stop it: the follow after the publication replays the saves
    after the snapshot. A deterministic fault of one page is that page's unknown row, and the rebuild publishes with
    it (D3). A race or a read failure fails the whole rebuild, which withdraws and records up to five blockers (D4).
    """
    from .governance import trusted_views
    from .kbdir import managed_join
    from .vault_store import read

    _reclaim_retired(ledger)
    if not _abort_build(ledger):
        return None
    with closing(ledger._connect(readonly=True)) as conn, ledger_snapshot(conn):
        before, outside = checkpoint(conn), _outside_rows(conn)
    reading: list[str] = []  # the page or file being read, which a whole failure names
    generation = before.generation + 1
    staged = published = False
    try:
        policy, selected = policy_key(vault), basis(vault)
        with ((closing(ledger._connect()) if drain is None else nullcontext(drain.connection)) as conn,
              ExitStack() as census):
            view, source = census.enter_context(_source_snapshot(vault))
            census.enter_context(read.pinned(vault, view))
            head = _head(view)
            reached = _audit_row(view.connection, head, source)
            # Claim the staging slot and install the build journal before the census reads any live cache row.
            if not _try_ledger_writer(conn):
                return None
            if _followed_since(conn, before, outside) is None:
                conn.rollback()
                return None
            _create_staged(conn, generation)
            _install_journal(conn)
            _put_meta(conn, _BUILD, {"owner": _PROCESS, "generation": generation})
            conn.commit()
            staged = True
            conn.execute("CREATE TEMP TABLE binding_census AS "
                         "SELECT *, CAST(NULL AS TEXT) AS policy_refs FROM media_bindings WHERE 0")
            conn.execute("CREATE INDEX temp.binding_census_companion ON binding_census(companion_rel)")
            conn.execute("CREATE INDEX temp.binding_census_binary ON binding_census(binary_rel)")
            conn.execute("CREATE TEMP TABLE displaced_census AS SELECT * FROM binding_census WHERE 0")
            conn.execute(f"CREATE TEMP TABLE side_census AS SELECT {_SIDE_COLUMNS} FROM media_reference_rows WHERE 0")
            conn.execute("CREATE UNIQUE INDEX temp.side_census_companion ON side_census(companion_rel)")
            placements = trash_metadata.PlacementCensus(vault)
            recorded = Recorded(vault)
            displaced: list[tuple[str, originals.DisplacedReference, Binding | None, bool, bool]] = []

            def take(rel: str, facts: PageFacts, *, owned: bool) -> None:
                if facts.binding is not None:
                    conn.execute("INSERT INTO binding_census VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                 (*_binding_values(facts.binding), facts.binding.policy_refs))
                if facts.side is not None:
                    _put_sides(conn, [facts.side], table="side_census")
                if facts.displaced is not None:
                    displaced.append((rel, *facts.displaced, owned))

            def fault(rel: str, binary: str | None, error: Exception) -> None:
                _put_sides(conn, [_unknown(rel, error, flagged=True, binary_rel=binary)], table="side_census")

            prefix = managed_join("")
            pages = trusted_views.source(view.connection, "store_pages")
            walk = view.connection.execute(
                f"SELECT path, body FROM {pages} WHERE path >= ? AND path < ? ORDER BY path",  # noqa: S608
                (prefix, prefix + "\U0010ffff"))
            while batch := walk.fetchmany(_PRIOR_BATCH):
                foreground_priority.check_stopped()
                # A page that was bound before this census and no longer names its original stays unknown (D3): the
                # prior binary is read for each batch of pages, never one query per page.
                prior = _published_binaries(conn, (rel for rel, _data in batch))
                for rel, data in batch:
                    if _skipped(rel):
                        continue
                    reading[:] = [rel]
                    take(rel, classify(vault, rel, data, selected=selected, placements=placements, recorded=recorded,
                                       include_retired=True, prior_binary=prior.get(rel)), owned=True)
            for rel, data, error in _left_out(vault, reading):
                if data is None:
                    _put_sides(conn, [_unknown(rel, error, flagged=False, owned=False)], table="side_census")
                else:
                    take(rel, classify(vault, rel, data, selected=selected, placements=placements, recorded=recorded,
                                       owned=False),
                         owned=False)
            reading.clear()
            _confirm_pages(conn, ledger, displaced, selected)
            _retire_census(vault, conn, placements, fault=fault)
            _fill_displaced(conn)  # A retired filing that a confirmed page still names stays counted.
            for companion, binary in conn.execute(
                    "WITH previously_bound AS (SELECT companion_rel, binary_rel FROM media_bindings UNION "
                    "SELECT companion_rel, binary_rel FROM media_reference_rows "
                    "WHERE counted = 0 AND flagged = 1 AND binary_rel IS NOT NULL) "
                    "SELECT b.companion_rel, b.binary_rel FROM previously_bound b "
                    "WHERE NOT EXISTS(SELECT 1 FROM binding_census n "
                    "WHERE n.companion_rel = b.companion_rel AND n.binary_rel = b.binary_rel) "
                    "AND NOT EXISTS(SELECT 1 FROM displaced_census d "
                    "WHERE d.companion_rel = b.companion_rel AND d.binary_rel = b.binary_rel) "
                    "AND NOT EXISTS(SELECT 1 FROM retired_census r "
                    "WHERE r.companion_rel = b.companion_rel AND r.binary_rel = b.binary_rel) "
                    # Only a row that names a reference keeps the total unknown; one that names none proves nothing.
                    "AND NOT EXISTS(SELECT 1 FROM side_census s "
                    "WHERE s.companion_rel = b.companion_rel AND s.counted = 0 AND s.names_reference = 1)").fetchall():
                if _page_exists(vault, companion):
                    fault(companion, binary, ValueError(_LOST_BINDING))
            for (binary,) in conn.execute("SELECT binary_rel FROM binding_census GROUP BY binary_rel "
                                          "HAVING COUNT(*) > 1").fetchall():
                for (companion,) in conn.execute("SELECT companion_rel FROM binding_census WHERE binary_rel = ?",
                                                 (binary,)).fetchall():
                    fault(companion, binary, ValueError("canonical companions disagree about one filing"))
                conn.execute("DELETE FROM binding_census WHERE binary_rel = ?", (binary,))
            placements.require_current()
            conn.commit()
            revision = view.revision
            # Staging and publication read only the ledger; a store snapshot held through them would keep every
            # later store commit in the WAL.
            census.close()
            _fill_staged(conn)
            _stage_cache(conn)
            used, conflicts = _stage_counts(conn)
            state = Checkpoint(generation, True, revision, head, policy,
                               policy_projection=selected.policy_projection)
            for _attempt in range(3):  # Retry late cache clocks without walking the vault again.
                if not _journal_refresh(conn):
                    return None
                if conn.execute(
                    "SELECT 1 FROM cache_census_witnesses w "
                    f"WHERE w.confirmed <> {_cache_witness()} "
                    f"OR w.confirmed <> {_cache_witness(suffix='_staged')} LIMIT 1",
                ).fetchone():
                    return None
                placements.require_current()
                result = _publish_staged(vault, ledger, before, outside, state, reached, used, conflicts)
                if result is None:
                    return None
                if result is not False:
                    state, published = result, True
                    break
            if not published:
                return None
    except (*RACES, ValueError, UnicodeError) as error:
        if isinstance(error, sqlite3.OperationalError) and _ledger_busy(error):
            return None
        where = getattr(error, "path", None) or (reading[0] if reading else "")
        log.warning("media binding rebuild failed at %s: %s", where or "the store", _reason(error))
        withdraw(vault)
        _record_failure(vault, [(where, _reason(error))] if where else [])
        return False
    finally:
        if staged and not published:
            _abort_build(ledger)
    _reclaim_retired(ledger)
    if drain is not None:
        drain.checkpoint = state
    # The follow replays the saves after the snapshot. A drain refuses whenever the head passed its census, so the
    # follow costs it nothing, and without it the projection would stay behind until the next save.
    follow_until(vault)
    return True


def _confirm_pages(conn: sqlite3.Connection, ledger,
                   displaced: list[tuple[str, originals.DisplacedReference, Binding | None, bool, bool]],
                   selected: Basis) -> None:
    """Count each displaced page that the media ledger confirms, and give each other one its unknown row (D3).

    The flag is set where today's rebuild raises: on a page whose own binding is displaced. A page that the
    store does not own never binds a row.
    """
    from .media_store import _reference_key

    conn.execute("CREATE TEMP TABLE cache_census_witnesses (binary_rel TEXT, reference TEXT, sha256 TEXT, "
                 "confirmed INTEGER NOT NULL, PRIMARY KEY (binary_rel, reference, sha256))")
    keys = [(ledger._relative(ledger.vault_root / error.binary.path), _reference_key(error.reference),
             error.binary.sha256)
            for _rel, error, *_rest in displaced]
    conn.executemany(
        "INSERT OR IGNORE INTO cache_census_witnesses VALUES (?, ?, ?, 0)", keys,
    )
    conn.execute(f"UPDATE cache_census_witnesses AS w SET confirmed = {_cache_witness()}")
    witnesses = {(row[0], row[1], row[2]) for row in conn.execute(
        "SELECT binary_rel, reference, sha256 FROM cache_census_witnesses WHERE confirmed = 1",
    )}
    confirmed = (key in witnesses for key in keys)
    for (rel, error, found, flag, owned), recorded in zip(displaced, confirmed, strict=True):
        if not recorded:
            _put_sides(conn, [_unknown(rel, ValueError("a page away from its original binds a version that the "
                                                       "media ledger does not record"), flagged=flag, owned=owned)],
                       table="side_census")
            continue
        if found is not None and owned:
            conn.execute("INSERT INTO displaced_census VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (*_binding_values(found), found.policy_refs))
        if error.reference.store == selected.store:
            _put_sides(conn, [_counted(rel, error.binary, error.reference, owned=owned, displaced=True)],
                       table="side_census")
    _fill_displaced(conn)


def _page_bytes(vault: Path, rel: str) -> bytes:
    """A page's bytes: from the pinned store snapshot for a page that the store owns (D3), else from the disk."""
    from .vault_store import read

    view = read.pinned_view(vault)
    if view is not None and _owned_page(rel):
        data = view.bodies([rel]).get(rel)
        if data is None:
            raise reserved_paths.ReservedPathLeafError("MISSING")
        return data
    # A census row names the spelling on disk, so open exactly it.
    return reserved_paths.read_generic_bytes(vault, rel, physical=True).data


def _page_exists(vault: Path, rel: str) -> bool:
    try:
        _page_bytes(vault, rel)
    except reserved_paths.ReservedPathLeafError as error:
        if error.code != "MISSING":
            raise
        return False
    return True


def _left_out(vault: Path, reading: list[str]) -> Iterator[tuple[str, bytes | None, BaseException | None]]:
    """Each page under the Knowledge Base that the store does not own, read from the disk by the census's reader.

    It yields a page's header, or the error that makes it unknown: a header that cannot be read, or a page that
    changed again when it was read once more after the walk. A change to a page or a folder that the store owns
    is the trail's to report. Raises a class in `RACES` when the walk fails, or a folder that it does not own
    changes during the walk.
    """
    from .kbdir import managed_join, managed_root_rel
    from .runtime_resources import SEMANTIC_SOURCE_MAX_BYTES
    from .vault import UnterminatedFrontmatter, read_frontmatter_header
    from .vault_store import ownership

    failed: list[tuple[str, BaseException]] = []
    changed: dict[str, str] = {}

    def outside(rel: str) -> bool:
        return rel.lower().endswith(".md") and not _owned_page(rel)

    def select(candidates: list[tuple[str, str]]) -> Iterator[str]:
        return (relative for relative, kind in candidates if kind == "file" and outside(managed_join(relative)))

    def entry_changed(relative: str, kind: str) -> None:
        rel = managed_join(relative)
        if (not ownership.owns_folder(rel)) if kind == "directory" else outside(rel):
            changed.setdefault(rel, kind)

    with reserved_paths.open_generic_tree(
        vault, managed_root_rel(), select=select, require_complete=True,
        markdown_header_limit=SEMANTIC_SOURCE_MAX_BYTES,
        markdown_header_failed=lambda relative, error: failed.append((managed_join(relative), error)),
        entry_changed=entry_changed,
    ) as entries:
        waiting: tuple[str, bytes] | None = None  # held until the walk moves on, which rechecks it
        for entry in entries:
            if waiting is not None and waiting[0] not in changed:
                reading[:] = [waiting[0]]
                yield waiting[0], waiting[1], None
            rel = managed_join(entry.relative_path)
            waiting = None if entry.markdown is None else (rel, entry.markdown)
            if entry.markdown is None:
                failed.append((rel, ValueError("a page header cannot be read")))
        if waiting is not None and waiting[0] not in changed:
            reading[:] = [waiting[0]]
            yield waiting[0], waiting[1], None
    for rel, error in failed:
        # A header that never closes is the whole page, so the per-page rule reads it as any other page.
        if isinstance(error, UnterminatedFrontmatter):
            yield rel, error.header, None
        else:
            yield rel, None, error
    for rel, kind in changed.items():
        reading[:] = [rel]
        if kind == "directory":
            raise reserved_paths.ReservedPathLeafError("IDENTITY_CHANGED")
        header_error: ValueError | None = None
        try:
            with reserved_paths.open_generic_binary(vault, rel, physical=True) as source:
                try:
                    data = read_frontmatter_header(source.stream, SEMANTIC_SOURCE_MAX_BYTES)
                except ValueError as error:
                    header_error = error
                source.require_current()
        except reserved_paths.ReservedPathLeafError as error:
            if error.code == "RESERVED_PATH":
                raise reserved_paths.ReservedPathLeafError("UNSAFE_PATH") from error
            if error.code not in reserved_paths.CHANGE_CODES:
                raise
            if error.code == "IDENTITY_CHANGED":
                yield rel, None, _KeptChanging("the page kept changing while it was read")
            continue  # a page that left is no page
        if header_error is not None:
            yield rel, None, header_error
        else:
            yield rel, data, None


def check_outside(vault: Path) -> bool:
    """Read the pages that the store does not own again, and publish the side rows that differ (D3, D4).

    The store sweep calls it. A check that fails, because a page kept changing or a read failed, keeps the
    projection as it is and runs again at the next sweep. True when the published rows match the pages.
    """
    vault = Path(vault).resolve()
    ledger = _ledger(vault, create=False)
    if not ledger.path.exists():
        return False
    with closing(ledger._connect(readonly=True)) as conn:
        before = checkpoint(conn)
        if not before.complete or not _side_table(conn):
            return False
        published = _outside_rows(conn)
    try:
        selected = basis(vault)
        placements = trash_metadata.PlacementCensus(vault)
        recorded = Recorded(vault)
        rows: dict[str, SideRow] = {}
        displaced: list[tuple[str, originals.DisplacedReference, Binding | None, bool, bool]] = []
        # The walk yields to requests between entries only in a bulk pass, and every sweep runs this one.
        # Under the identity gate the thread holds a boundary, so it never parks there.
        with foreground_priority.bulk():
            for rel, data, error in _left_out(vault, []):
                if data is None:
                    if isinstance(error, _KeptChanging):
                        return False
                    rows[rel] = _unknown(rel, error, flagged=False, owned=False)
                    continue
                facts = classify(vault, rel, data, selected=selected, placements=placements, recorded=recorded, owned=False)
                if facts.side is not None:
                    rows[rel] = facts.side
                if facts.displaced is not None:
                    displaced.append((rel, *facts.displaced, False))
        if displaced:
            from .media_store import recorded_versions

            confirmed = recorded_versions(vault, [(item[1].binary, item[1].reference) for item in displaced])
            for (rel, error, *_rest), recorded in zip(displaced, confirmed, strict=True):
                if not recorded:
                    rows[rel] = _unknown(rel, ValueError("a page away from its original binds a version that the "
                                                         "media ledger does not record"), flagged=False, owned=False)
                elif error.reference.store == selected.store:
                    rows[rel] = _counted(rel, error.binary, error.reference, owned=False, displaced=True)
        placements.require_current()
    except (*RACES, ValueError, UnicodeError) as error:
        log.info("media binding check of pages outside the store failed; the next sweep runs it: %s", _reason(error))
        return False
    if rows == published:
        return True
    # The sweep runs it in store mode only. Side rows are no canonical content, so the commit generation stays.
    with _store_publication(vault), closing(ledger._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # A follow never writes these rows, so a round that it published during the walk leaves this read current;
        # requiring the checkpoint read before the walk would starve this check under steady saves.
        current = checkpoint(conn)
        if not current.complete or _outside_rows(conn) != published:
            return False
        stamp, side = _total_stamp(conn), side_generation(conn)
        edits = None
        touched = tuple(sorted((published.keys() - rows.keys()) |
                               {rel for rel, row in rows.items() if published.get(rel) != row}))
        changed = tuple(rows[rel] for rel in touched if rel in rows)
        if stamp is not None and stamp.checkpoint == current and stamp.side == side:
            delta = _Round((), touched, (), changed)
            edits = _version_edits(conn, _removed_versions(conn, delta, ()), _new_versions(delta))
        conn.executemany("DELETE FROM media_reference_rows WHERE companion_rel = ? AND owned = 0",
                         ((rel,) for rel in published.keys() - rows.keys()))
        _put_sides(conn, changed)
        state = replace(current, generation=current.generation + 1)
        _record(conn, state)
        if side == current.generation:
            _put_meta(conn, _SIDE, state.generation)
        if edits is not None:
            _stamp_total(conn, stamp, state.generation if side == current.generation else side, edits, state)
    return True


def _outside_rows(conn: sqlite3.Connection) -> dict[str, SideRow]:
    """The published side rows of the pages that the store does not own, which only `check_outside` writes."""
    return {row[0]: SideRow(row[0], bool(row[1]), bool(row[2]), bool(row[3]), *row[4:10], bool(row[10]), row[11], bool(row[12]))
            for row in conn.execute(f"SELECT {_SIDE_COLUMNS} FROM media_reference_rows WHERE owned = 0")}


def _confirm_displaced(vault: Path, conn: sqlite3.Connection,
                       displaced: list[tuple[originals.DisplacedReference, Binding]], *,
                       drain: DrainSnapshot | None = None) -> None:
    """Count each displaced page that the media ledger confirms, once per original; any other is unknown.

    Such a page holds no original beside it, and several pages may name one original. A canonical
    companion's binding wins, then the first displaced page in path order, as `media_store.evicted_members`
    lists an original once; the census keeps every confirmed page, so none reads as a lost binding.
    """
    if not displaced:
        return
    from .media_allowance import BLOCKERS_SHOWN
    from .media_store import recorded_versions

    recorded = recorded_versions(vault, [(error.binary, error.reference) for error, _binding in displaced])
    if not all(recorded):
        if drain is not None:
            missing = (binding.companion_rel for (_, binding), present in zip(displaced, recorded, strict=True)
                       if not present)
            drain.unresolved = tuple(islice(missing, BLOCKERS_SHOWN))
        raise ValueError("a page away from its original binds a version that the media ledger does not record")
    conn.executemany("INSERT INTO displaced_census VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     ((*_binding_values(binding), binding.policy_refs) for _error, binding in displaced))
    _fill_displaced(conn)


def _fill_displaced(conn: sqlite3.Connection) -> None:
    """Give each original that only confirmed displaced pages name one binding, the first in path order."""
    conn.execute("INSERT INTO binding_census SELECT d.* FROM displaced_census d "
                 "WHERE NOT EXISTS(SELECT 1 FROM binding_census b WHERE b.binary_rel = d.binary_rel) "
                 "AND d.companion_rel = (SELECT MIN(x.companion_rel) FROM displaced_census x "
                 "WHERE x.binary_rel = d.binary_rel)")


def unrepresented_displaced(conn: sqlite3.Connection) -> Iterator[originals.BinaryBinding]:
    """Give drain the displaced originals that its one binding per filing does not cover."""
    if not conn.execute("SELECT 1 FROM displaced_census LIMIT 1").fetchone():
        return
    conn.execute("CREATE INDEX temp.binding_census_object ON binding_census(object_key, sha256, size)")
    rows = conn.execute(
        "SELECT DISTINCT d.binary_rel, d.sha256, d.size FROM displaced_census d WHERE NOT EXISTS "
        "(SELECT 1 FROM binding_census b WHERE b.object_key = d.object_key AND b.sha256 = d.sha256 "
        "AND b.size = d.size) ORDER BY d.binary_rel, d.sha256, d.size",
    )
    for row in rows:
        yield originals.BinaryBinding(*row)


def _retire_census(vault: Path, conn: sqlite3.Connection, placements: trash_metadata.PlacementCensus, *,
                   fault: Callable[[str, str | None, Exception], None] | None = None) -> None:
    """Exclude only a completed, version-witnessed transfer to a current Trash binding.

    In store mode the rebuild passes ``fault``, which takes the page whose witness no longer holds instead of the
    raise, and pins its snapshot, from which the source companion and its original's presence are read (D3).
    """
    from .kbdir import managed_join

    def broken(rel: str, binary: str | None, error: ValueError) -> None:
        if fault is None:
            raise error
        fault(rel, binary, error)

    conn.execute("CREATE TEMP TABLE retired_census (binary_rel TEXT PRIMARY KEY, companion_rel TEXT NOT NULL)")
    prefix = managed_join(f"{trash_metadata.TRASH_SUBPATH}/")
    for row in conn.execute("SELECT * FROM binding_census WHERE binary_rel >= ? AND binary_rel < ? "
                            "AND reference IS NOT NULL ORDER BY binary_rel", (prefix, prefix + "\U0010ffff")).fetchall():
        foreground_priority.check_stopped()
        retirement = placements.retirement(row["binary_rel"])
        if retirement is None:
            continue
        trash = retirement.trash
        if ((row["binary_rel"], row["sha256"], row["size"]) != (trash.path, trash.sha256, trash.size)
                or originals.stored_reference(json.loads(row["reference"])) != retirement.reference):
            broken(row["companion_rel"], None, ValueError("Trash retirement no longer has its exact recovery binding"))
            continue
        source = conn.execute("SELECT * FROM binding_census WHERE binary_rel = ? AND companion_rel = ?",
                              (retirement.source.path, retirement.companion)).fetchone()
        if trash_metadata.binary_exists(vault, retirement.source.path):
            continue  # An ordinary original at the old path is a new lifetime.
        if source is None:
            continue  # Canonical absence leaves no historical binding to exclude.
        if (source["sha256"], source["size"], source["companion_hash"], source["reference"]) != (
                retirement.source.sha256, retirement.source.size, retirement.after, None):
            broken(retirement.companion, None,
                   ValueError("the source retirement has not reached its witnessed companion state"))
            continue
        data = _page_bytes(vault, retirement.companion)
        fields = _parse(data)[0]
        if (hashlib.sha256(data).hexdigest() != retirement.after
                or fields.get("original_retirement_meta") != trash.path + trash_metadata.METADATA_SUFFIX):
            broken(retirement.companion, None, ValueError("the source companion has no reciprocal retirement witness"))
            continue
        conn.execute("INSERT INTO retired_census VALUES (?, ?)", (source["binary_rel"], source["companion_rel"]))
    conn.execute("DELETE FROM binding_census WHERE binary_rel IN (SELECT binary_rel FROM retired_census)")


# Per process: one census at a time. The media ledger records a failed one for every process (D4).
_census_lock = threading.Lock()
_rebuilds_refused = False


def refuse_rebuilds() -> None:
    """Mark this process as one that never rebuilds the projection: the media worker process (D4)."""
    global _rebuilds_refused
    _rebuilds_refused = True


def recover(vault: Path, *, sweep: bool = False) -> bool:
    """Make the physical projection current; True when eviction may use it.

    Background passes call this outside any guard, since the census takes its own; a request or an eviction never
    does. In store mode it first follows the trail to the head that it read when it started, and the store sweep
    passes ``sweep``, which also checks the pages that the store does not own. It rebuilds only for a reason that
    the projection owns (D4), never for lag or an unknown row, and never in the media worker process. A census
    that lost a race runs again on the next pass. A failed census runs again when the generation moves, once
    after start for a record from an earlier process, and in store mode at the next store sweep.
    """
    from .vault_store import mode

    vault = Path(vault).resolve()
    ledger = _ledger(vault, create=False)
    if not ledger.path.exists() or not _tracks_bindings(vault, ledger):
        return False
    with _census_lock:
        store = mode.store_mode_for_reads(vault)
        if store:
            follow_until(vault)
        with closing(ledger._connect(readonly=True)) as conn:
            ready = current(vault, conn, kind=CURSOR if store else EVICTION)
            generation, record = checkpoint(conn).generation, failed_rebuild(conn)
        if not ready:
            if _rebuilds_refused:
                return False
            if (record is not None and record.generation == generation and record.process == _PROCESS
                    and not (store and sweep)):
                return False
            if not rebuild(vault):  # A raced census (None) is not a failure either.
                return False
        elif store and sweep:
            check_outside(vault)
        with closing(ledger._connect(readonly=True)) as conn:
            return current(vault, conn)


def unreferenced(
    vault: Path, *, after: str = "", limit: int | None = None, batch: int = 1024,
) -> Iterator[tuple[str, str]] | None:
    """The (logical path, companion path) of each binding without a recovery reference in the selected store.

    These are the bindings that an offload may still need. None when the projection is not current, because only a
    complete census proves that it misses no binding. A row names what the last census or delta saw; a caller
    resolves each one before it acts on it. Rows come in path order: `after` resumes behind a path, and `limit`
    ends the read after that many rows.
    """
    ledger = _ledger(vault, create=False)
    if not ledger.path.exists():
        return None
    with closing(ledger._connect(readonly=True)) as conn:
        # Not EVICTION, which one flagged page would fail on every pass: the scan reads the flagged pages beside
        # these rows (`flagged_companions`), so the side table that lists them must be in step instead.
        if not current(vault, conn, kind=CANDIDATES):
            return None

    def rows() -> Iterator[tuple[str, str]]:
        cursor, left = after, limit
        while left is None or left > 0:
            size = batch if left is None else min(batch, left)
            # Keyset pages bound each read; a connection is held only while one page is read.
            with closing(ledger._connect(readonly=True)) as conn:
                page = conn.execute("SELECT binary_rel, companion_rel FROM media_bindings "
                                    "WHERE binary_rel > ? AND reference IS NULL ORDER BY binary_rel LIMIT ?",
                                    (cursor, size)).fetchall()
            yield from ((row[0], row[1]) for row in page)
            if len(page) < size:
                return
            cursor = page[-1][0]
            if left is not None:
                left -= len(page)

    return rows()


def _has_policy_projection(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'media_policy_filings'").fetchone() is not None


def _policy_ready(vault: Path, conn: sqlite3.Connection) -> bool:
    try:
        return (_policy_enabled(originals.configuration(vault))
                and checkpoint(conn).policy_projection and current(vault, conn)
                and _has_policy_projection(conn))
    except (*RACES, ValueError):  # ValueError: a malformed configuration
        return False


def policy_keys(vault: Path, conn: sqlite3.Connection, *, after: str = "", limit: int) -> tuple[str, ...] | None:
    """Read one page of physical object keys from the current opted-in projection."""
    with ledger_snapshot(conn):
        if not 0 < limit <= _POLICY_PAGE or not _policy_ready(vault, conn):
            return None
        # Each step seeks past all aliases of the previous key in the existing physical binding index.
        rows = conn.execute(
            "WITH RECURSIVE keys(object_key, ordinal) AS ("
            " SELECT (SELECT MIN(object_key) FROM media_bindings WHERE object_key > ?), 1"
            " UNION ALL SELECT (SELECT MIN(b.object_key) FROM media_bindings b WHERE b.object_key > keys.object_key), "
            " ordinal + 1 FROM keys WHERE object_key IS NOT NULL AND ordinal < ?"
            ") SELECT object_key FROM keys WHERE object_key IS NOT NULL ORDER BY ordinal",
            (after, limit),
        )
        return tuple(row[0] for row in rows)


def policy_filings(
    vault: Path, conn: sqlite3.Connection, keys: Iterable[str], *, limit: int = _POLICY_PAGE,
) -> dict[str, tuple[PolicyFiling, ...] | None] | None:
    """Read exact per-filing facts in a bounded page. The caller guards any admission that uses them.

    An unknown object returns None for its key. When the page fills, the first
    unread key and later keys are unknown. An absent object has an empty tuple.
    An unusable source frontier returns None for the whole page.
    """
    with ledger_snapshot(conn):
        requested = tuple(islice(keys, _POLICY_PAGE + 1))
        if not 0 < limit <= _POLICY_PAGE or len(requested) > _POLICY_PAGE or not _policy_ready(vault, conn):
            return None
        if not requested:
            return {}
        rows = conn.execute(
            "SELECT b.*, p.refs FROM media_bindings b LEFT JOIN media_policy_filings p "
            "ON p.binary_rel = b.binary_rel AND p.companion_hash = b.companion_hash "
            "WHERE b.object_key IN (SELECT value FROM json_each(?)) "
            "ORDER BY b.object_key, b.binary_rel LIMIT ?",
            (json.dumps(requested), limit + 1),
        ).fetchall()
        first_incomplete = rows[limit]["object_key"] if len(rows) > limit else None
        filings: dict[str, list[PolicyFiling] | None] = {
            key: [] if first_incomplete is None or key < first_incomplete else None for key in requested
        }
        for row in rows[:limit]:
            group = filings[row["object_key"]]
            if group is None:
                continue
            filing = _policy_filing(row)
            if filing is None or (group and (group[0].sha256, group[0].size) != (filing.sha256, filing.size)):
                filings[row["object_key"]] = None
            else:
                group.append(filing)
        return {key: None if group is None else tuple(group) for key, group in filings.items()}


def _policy_filing(row: sqlite3.Row) -> PolicyFiling | None:
    if row["refs"] is None:
        return None
    try:
        raw = json.loads(row["refs"])
    except (ValueError, TypeError, RecursionError):
        return None
    references = originals.replica_references(raw)
    if not isinstance(raw, list) or len(references) != len(raw):
        return None
    return PolicyFiling(*row[:6], bool(row["resident_only"]), references)


class ObjectBindingProofLimit(Exception):
    """The allowed input cannot establish every binding of this object."""


def object_facts(conn: sqlite3.Connection, key: str, *, binding_limit: int | None = None) -> ObjectFacts | None:
    """Aggregate one object's bindings and captured pins with indexed ledger reads."""
    with ledger_snapshot(conn):
        state = checkpoint(conn)
        if not state.complete:
            return None
        parameters: dict[str, str | int] = {"key": key}
        bindings = "media_bindings"
        if binding_limit is not None:
            # The indexed seek and sentinel precede both aggregation and deduplication.
            bindings = "(SELECT * FROM media_bindings WHERE object_key = :key ORDER BY binary_rel LIMIT :limit)"
            parameters["limit"] = binding_limit + 1
        row = conn.execute(
            "SELECT COUNT(*), MIN(b.sha256), MAX(b.sha256), MIN(b.size), MAX(b.size), "
            "MAX(b.resident_only), MIN(b.reference IS NOT NULL), MAX(c.owner_read) "
            f"FROM {bindings} b LEFT JOIN media_cache c ON c.binary_rel = b.object_key WHERE b.object_key = :key",
            parameters).fetchone()
        if binding_limit is not None and row[0] > binding_limit:
            raise ObjectBindingProofLimit()
        if row[0] == 0 or row[1] != row[2] or row[3] != row[4]:
            return None
        # Legacy NULL pins retain bytes until startup recovery resolves them. A claimed
        # pending job pins; an unclaimed pending job deliberately does not (`media_store._job_pin`).
        from .media_store import _job_pin

        pinned = bool(conn.execute(
            "SELECT EXISTS(SELECT 1 FROM media_access WHERE object_key = :key OR object_key IS NULL) "
            f"OR {_job_pin('jobs.object_key = :key OR jobs.object_key IS NULL')} "
            "OR EXISTS(SELECT 1 FROM media_drain WHERE latched = 1 AND proof_version = 1)", {"key": key}).fetchone()[0])
        pointers = conn.execute(
            f"SELECT reference, MIN(binary_rel) FROM {bindings} b WHERE object_key = :key AND reference IS NOT NULL "
            "GROUP BY reference ORDER BY reference", parameters).fetchall()
        references = tuple(originals.stored_reference(json.loads(item[0])) for item in pointers)
        if any(reference is None for reference in references):
            return None
        return ObjectFacts(key, row[1], row[3], row[0], bool(row[5]), bool(row[6]), row[7], pinned, references,
                           tuple(item[1] for item in pointers), state)


# The owner total (design D1). A guarded read uses only the projection's stamped scalars and indexed slices.
_CONFLICT = "one stored version has conflicting bindings"
REUSE_LIMIT = 8
# This covers candidates that the key version, Trash, or displacement filters later reject.
_REUSE_SEARCH = REPLAY_ROWS


@dataclass(frozen=True, slots=True)
class OwnerTotal:
    """The owner total that the projection gives, read in one ledger transaction (D1).

    ``unknown`` names up to five pages that make it unknown, with their reasons: unknown rows, then the pages of
    conflicting versions. ``conflicts`` counts the versions that rows name with two sizes, digests or references.
    ``figures`` holds each requested version's figure, and ``reuse`` up to 8 versions of the requested bytes,
    each as (original path, reference). ``stalled`` names what keeps a stuck follow at this checkpoint
    (`stalled_follow`).
    """

    checkpoint: Checkpoint
    side_generation: int | None
    identity: AuditRow | None
    failed: FailedRebuild | None
    used_bytes: int | None
    conflicts: int | None
    unknown: tuple[tuple[str, str], ...]
    figures: dict[media_version_counts.Key, Figure | None]
    reuse: tuple[tuple[str, str], ...]
    stalled: tuple[tuple[str, str], ...] = ()


def _read_total(conn: sqlite3.Connection, *, versions: Iterable[media_version_counts.Key] = (),
                reuse: tuple[str, int, str] | None = None,
                unknown_limit: int = 5) -> OwnerTotal:
    state, side = checkpoint(conn), side_generation(conn)
    has_side = _side_table(conn)
    stamp = _total_stamp(conn)
    if stamp is not None and stamp.checkpoint == state and stamp.side == side:
        used, conflicts = stamp.used_bytes, stamp.conflicts
    else:
        used, conflicts = None, None
    unknown: list[tuple[str, str]] = []
    if has_side:
        unknown.extend((row[0], row[1] or "") for row in conn.execute(
            "SELECT companion_rel, reason FROM media_reference_rows WHERE counted = 0 AND names_reference = 1 "
            "ORDER BY companion_rel LIMIT ?", (unknown_limit,)))
    if conflicts and len(unknown) < unknown_limit:
        unknown.extend((path, _CONFLICT) for path in
                       media_version_counts.conflict_paths(conn, limit=unknown_limit - len(unknown)))
    figures = {version: media_version_counts.figure(conn, version) for version in versions} if used is not None else {}
    candidates = _reuse_rows(conn, reuse, side=has_side) if reuse is not None else ()
    return OwnerTotal(state, side, _identity(conn), failed_rebuild(conn), used, conflicts, tuple(unknown), figures,
                      candidates, stalled_follow(conn))


def _reuse_rows(conn: sqlite3.Connection, reuse: tuple[str, int, str], *, side: bool) -> tuple[tuple[str, str], ...]:
    """Up to 8 versions of these (digest, size, key version), one live filing each: (original path, reference)."""
    from .kbdir import managed_join

    trash = managed_join(f"{trash_metadata.TRASH_SUBPATH}/")
    # A displaced page has a counted side row, and a Trash page sits under the Trash folder: neither is reused.
    displaced = (" AND NOT EXISTS(SELECT 1 FROM media_reference_rows r WHERE r.companion_rel = b.companion_rel "
                 "AND r.counted = 1)") if side else ""
    rows = conn.execute(
        "WITH candidates AS MATERIALIZED (SELECT binary_rel, companion_rel, reference FROM media_bindings "
        "WHERE sha256 = ? AND size = ? LIMIT ?) "
        "SELECT b.binary_rel, b.reference, json_extract(b.reference, '$.object'), "
        "json_extract(b.reference, '$.version') FROM candidates b WHERE b.reference IS NOT NULL "
        "AND json_extract(b.reference, '$.key_version') = ? AND substr(b.companion_rel, 1, ?) <> ?"
        f"{displaced} ORDER BY b.binary_rel", (reuse[0], reuse[1], _REUSE_SEARCH, reuse[2], len(trash), trash),
    )
    selected: dict[media_version_counts.Key, tuple[str, str]] = {}
    for binary, reference, obj, version in rows:
        selected.setdefault((obj, version), (binary, reference))
        if len(selected) == REUSE_LIMIT:
            break
    return tuple(selected.values())


def reuse_versions(vault: Path, digest: str, size: int, key_version: str) -> tuple[tuple[str, str], ...]:
    """The published reuse slice of these bytes (D1), for a reader that shares one total across originals."""
    ledger = _ledger(vault, create=False)
    if not ledger.path.exists():
        return ()
    with closing(ledger._connect(readonly=True)) as conn:
        conn.execute("BEGIN")
        if not _created(conn):
            return ()
        return _reuse_rows(conn, (digest, size, key_version), side=_side_table(conn))


def owner_total(vault: Path) -> OwnerTotal | None:
    """Read the published owner total in one ledger read transaction, outside any boundary (D1); None with no ledger."""
    ledger = _ledger(vault, create=False)
    if not ledger.path.exists():
        return None
    with closing(ledger._connect(readonly=True)) as conn:
        if not _created(conn):
            return None
        conn.execute("BEGIN")
        try:
            return _read_total(conn)
        finally:
            conn.rollback()


# The closed outcomes of a total at the store's head (`HeadTotal.state`).
COUNTED, UNKNOWN, WAIT, BUSY = "counted", "unknown", "wait", "busy"


@dataclass(frozen=True, slots=True)
class HeadTotal:
    """The owner total at the store's head, read without the boundary and without a write (D5).

    ``state`` is COUNTED with ``used_bytes``; UNKNOWN with up to five ``blockers`` (unknown rows, conflicts, a
    failed rebuild that no rebuild has retried, or what keeps a stuck follow from passing an audit row); WAIT for a
    projection that needs a rebuild or follow; and BUSY when the audit suffix holds more than the bound, ``rows``
    long. ``figure`` is the requested version's figure.
    """

    state: str
    used_bytes: int | None = None
    figure: Figure | None = None
    blockers: tuple[tuple[str, str], ...] = ()
    rows: int = 0
    reason: str | None = None
    reuse: tuple[tuple[str, str], ...] = ()


def head_total(vault: Path, *, version: media_version_counts.Key | None = None, reuse: tuple[str, int, str] | None = None,
               limit: int = UPLOAD_SUFFIX_ROWS) -> HeadTotal:
    """The owner total at the store's head: the projection's total, corrected in memory by the audit suffix (D5).

    It reads the checkpoint and the D1 total in one ledger read transaction, then one store snapshot, and derives
    the suffix's pages from that snapshot as a follow does. It writes nothing. Raises a class in `RACES` for a
    race or a read failure.
    """
    from .vault_store import mode, read

    vault = Path(vault).resolve()
    ledger = _ledger(vault, create=False)
    if not ledger.path.exists() or not mode.store_mode_for_reads(vault):
        return HeadTotal(WAIT, reason="the projection needs a rebuild")
    with closing(ledger._connect(readonly=True)) as conn:
        if not _created(conn):
            return HeadTotal(WAIT, reason="the projection needs a rebuild")
        conn.execute("BEGIN")
        try:
            total = _read_total(conn, versions=() if version is None else (version,), reuse=reuse)
            state, identity = total.checkpoint, total.identity
            if (not state.complete or state.seq is None or state.policy != policy_key(vault)
                    or total.side_generation != state.generation or identity is None or identity.seq != state.seq):
                if total.failed is not None and total.failed.generation == state.generation:
                    return HeadTotal(UNKNOWN, blockers=total.failed.blockers,
                                     reason="the last rebuild could not read the notes")
                return HeadTotal(WAIT, reason="the projection needs a rebuild")
            if total.stalled:
                # The follow cannot pass a row, and the suffix would meet the same fault: unknown, never busy.
                return HeadTotal(UNKNOWN, blockers=total.stalled, reason="the projection cannot follow a change")
            if total.used_bytes is None or total.conflicts is None:
                return HeadTotal(WAIT, reason="the allowance is being counted")
            with _source_snapshot(vault) as (view, source):
                head = _head(view)
                if state.seq > head or _audit_row(view.connection, state.seq, source) != identity:
                    return HeadTotal(WAIT, reason="the audit trail no longer holds the followed row")
                if head - state.seq > limit:
                    return HeadTotal(BUSY, rows=head - state.seq,
                                     reason="the projection lags the store")
                rows = view.connection.execute("SELECT path, from_path FROM store_audit WHERE seq > ? AND seq <= ? "
                                               "ORDER BY seq", (state.seq, head)).fetchall()
                if any(row[0] is None for row in rows):
                    return HeadTotal(WAIT, reason="a migration or a rollback replaced the store's pages")
                derived = None
                if rows:
                    paths = tuple(dict.fromkeys(path for row in rows for path in row if path is not None))
                    selected = basis(vault)

                    def derive() -> _Round:
                        with read.pinned(vault, view):
                            return _derive_round(vault, conn, view, paths, selected)

                    # The checkpoint and side generation fix the published rows that the derivation reads; the
                    # head and the store file fix the suffix and its pages.
                    flight = (vault, state.generation, state.seq, total.side_generation, state.policy, head, source,
                              selected)
                    try:
                        derived = _shared_suffix(flight, derive)
                    except _Displaced:
                        return HeadTotal(WAIT, reason="a page away from its original changed")
                return _corrected(total, derived, conn, version, len(rows))
        finally:
            conn.rollback()


#: The suffix derivations that `head_total` runs now, by what they read (D5).
_SUFFIX_FLIGHTS: dict[tuple, Future] = {}
_SUFFIX_FLIGHTS_LOCK = threading.Lock()


def _shared_suffix(flight: tuple, derive: Callable[[], _Round]) -> _Round:
    """Derive once for every check that asks with the same ``flight`` meanwhile; each gets the result or the error.

    Concurrent uploads during a backlog would otherwise each derive the same suffix of up to `UPLOAD_SUFFIX_ROWS`
    audit rows on its own request thread. A check that arrives after the derivation ended derives again.
    """
    with _SUFFIX_FLIGHTS_LOCK:
        running = _SUFFIX_FLIGHTS.get(flight)
        if running is None:
            running = _SUFFIX_FLIGHTS[flight] = Future()
            leads = True
        else:
            leads = False
    if not leads:
        return running.result()
    try:
        derived = derive()
    except BaseException as error:
        running.set_exception(error)
        raise
    else:
        running.set_result(derived)
        return derived
    finally:
        with _SUFFIX_FLIGHTS_LOCK:
            del _SUFFIX_FLIGHTS[flight]


def _corrected(total: OwnerTotal, derived: _Round | None, conn: sqlite3.Connection,
               version: media_version_counts.Key | None, rows: int) -> HeadTotal:
    """Correct the published total for the pages that the suffix derives (D5 step 5)."""
    if total.used_bytes is None or total.conflicts is None:
        return HeadTotal(WAIT, reason="the allowance is being counted")
    figure = total.figures.get(version) if version is not None else None
    if derived is None:
        if total.unknown or total.conflicts:
            return HeadTotal(UNKNOWN, blockers=total.unknown[:5], reason="a note cannot be counted")
        return HeadTotal(COUNTED, total.used_bytes, figure, reuse=total.reuse)
    paths, companions = set(derived.paths), set(derived.companions)
    added = _new_versions(derived)
    old = _affected_bindings(conn, derived.paths)
    edits = _version_edits(conn, _removed_versions(conn, derived, old), added)
    used, conflicts = total.used_bytes, total.conflicts
    conflicting: set[str] = set()
    for key, edit in edits.items():
        used += edit.bytes
        conflicts += edit.conflicts
        if edit.after is not None and edit.after.conflict:
            new_facts = added.get(key, ())
            witness = new_facts[0][1] if new_facts else _conflict_witness(
                conn, key, removed_paths=paths, removed_sides=companions,
            )
            if witness is not None:
                conflicting.add(witness)
        if key == version:
            figure = edit.after
    # At most every derived page drops out of the published unknown rows, so this many still name five.
    published_unknown = conn.execute(
        "SELECT companion_rel, reason FROM media_reference_rows WHERE counted = 0 AND names_reference = 1 "
        "ORDER BY companion_rel LIMIT ?", (5 + len(companions),)).fetchall()
    unknown = [*((row[0], row[1] or "") for row in published_unknown if row[0] not in companions),
               *((side.companion_rel, side.reason or "") for side in derived.sides
                 if not side.counted and side.names_reference)]
    if conflicts:
        unknown.extend((page, _CONFLICT) for page in conflicting)
        unknown.extend((path, _CONFLICT) for path in
                       media_version_counts.conflict_paths(conn, skip=set(edits), limit=5))
    if unknown or conflicts:
        return HeadTotal(UNKNOWN, blockers=tuple(sorted(dict.fromkeys(unknown))[:5]), rows=rows,
                         reason="a note cannot be counted")
    return HeadTotal(COUNTED, used, figure, rows=rows, reuse=total.reuse)
