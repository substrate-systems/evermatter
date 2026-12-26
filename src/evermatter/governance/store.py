"""Per-machine governance sidecar and its monotonic schema owner.

`.governance.sqlite` is never synced, and its compiled policy is rebuildable
at any time from `_Governance/**.yaml`. In schema v3 it is never the
enforcement authority (design decision D6): `policy.load`,
`membership.evaluate` and `decisions.decide` run entirely in-process off the
parsed YAML. In an enrolled schema v4 store, `policy.load` reads the active
policy generation from it (`schema_v4.load_active_policy`). The file also
keeps state that nothing else records: the receipt chain head and
its key, withhold tokens and their signing key, grants, proposals and
journals, and, from schema v4 (`schema_v4`), authorization sessions. So the
file as a whole is not rebuildable, and the vault backup keeps it.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from .. import index_paths, request_budget, reserved_paths, sidecar_store
from ..cli_ops import OpError

if TYPE_CHECKING:
    from .authorization_custody import AuthorizationCustody
    from .schema_v4 import MigrationSeed, VerifiedActiveGovernanceState

SCHEMA_USER_VERSION = 3
DATA_TABLE = "compiled_policy"
_INITIALIZED_SIDECARS_MAX = 64
_INITIALIZED_SIDECARS: OrderedDict[
    Path, tuple[int, int, int, int, int, str]
] = OrderedDict()
_INITIALIZED_SIDECARS_LOCK = threading.Lock()
_Read = TypeVar("_Read")
#: The `user_version` of a file that `open_connection` has created and not yet migrated. It creates the schema in one
#: transaction, so such a file holds no table. A read holds no lock against its creator, so it can open the file in that
#: state and takes it for a store that is not there yet.
_STORE_IN_CREATION = 0


class _UnfinishedStore(FileNotFoundError):
    """A file at `_STORE_IN_CREATION` that already holds a table, which a store in creation never does."""


class UnsupportedGovernanceSchema(RuntimeError):
    """The authoring core cannot safely interpret this sidecar version."""

    # Positional arguments stay as RuntimeError takes them: callers raise it bare or with a message.
    def __init__(self, *args: object, version: int | None = None) -> None:
        super().__init__(*args)
        self.version = version


class GovernanceStoreUnreadable(RuntimeError):
    """A sidecar exists at the bound path but cannot be read as v3 or v4.

    Reporting an unreadable store as "no schema" is what let a read-only
    mount look identical to a cell that had never opened its governance
    store at all.  The message is deliberately fixed: this classification
    reaches operator-facing terminals, so it carries neither the path nor
    the underlying exception text.
    """

    def __init__(self) -> None:
        super().__init__("governance store is present but unreadable")


class GovernanceStoreNewerSchema(GovernanceStoreUnreadable):
    """The sidecar's schema is newer than this release reads, so it may hold what this release cannot see."""


class GovernanceStoreContended(GovernanceStoreUnreadable):
    """A lock kept the read out past its own wait; a later read can succeed."""


def _reset_initialized_sidecars_after_fork() -> None:
    global _INITIALIZED_SIDECARS, _INITIALIZED_SIDECARS_LOCK
    _INITIALIZED_SIDECARS = OrderedDict()
    _INITIALIZED_SIDECARS_LOCK = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_initialized_sidecars_after_fork)


def sidecar_path(vault_root: Path) -> Path:
    return index_paths.governance_sidecar_path(Path(vault_root))


def open_readonly_connection(vault_root: Path) -> sqlite3.Connection | None:
    """Open an existing supported sidecar without migration, DDL, or creation."""

    try:
        connection, version = _open_existing_read_connection(vault_root)
    except (FileNotFoundError, RuntimeError, sqlite3.Error, OSError):
        return None
    if version != SCHEMA_USER_VERSION:
        connection.close()
        return None
    return connection


def open_receipt_read_connection(vault_root: Path, *, deadline: float | None) -> sqlite3.Connection:
    """Read receipts from the existing supported v3 or v4 sidecar without migration or busy waits."""
    connection, _version = _open_existing_read_connection(vault_root, deadline=deadline)
    return connection


def _open_existing_read_connection(
    vault_root: Path, *, deadline: float | None = None,
) -> tuple[sqlite3.Connection, int]:
    def attempt() -> tuple[sqlite3.Connection, int]:
        connection: sqlite3.Connection | None = None
        # Scope exit can refuse the opened target, so cleanup encloses every scope.
        try:
            path = sidecar_path(vault_root)
            with _unguarded_read_target(vault_root, path) as retained_path:
                connection = _connect_read(f"{retained_path.as_uri()}?mode=ro")
                _interrupt_at_deadline(connection, deadline)
                connection.execute("PRAGMA query_only=ON")
                version = int(
                    connection.execute("PRAGMA user_version").fetchone()[0]
                )
                from . import schema_v4

                if version == _STORE_IN_CREATION:
                    # One statement, so that the version and the tables are of one snapshot.
                    version, holds_schema = connection.execute(
                        "SELECT user_version, EXISTS(SELECT 1 FROM sqlite_master) FROM pragma_user_version"
                    ).fetchone()
                    if version == _STORE_IN_CREATION:
                        raise (_UnfinishedStore if holds_schema else FileNotFoundError)(path)
                if version not in (SCHEMA_USER_VERSION, schema_v4.SCHEMA_USER_VERSION):
                    raise UnsupportedGovernanceSchema(
                        "governance read requires an existing v3 or v4 store",
                        version=version,
                    )
                _wait_for_locks_after_the_guard(connection, deadline, 5)
            return connection, version
        except BaseException:
            if connection is not None:
                connection.close()
            raise

    try:
        return _attempts_outside_the_guard(deadline, 5, attempt)
    except Exception as error:
        _stop_contended_read(error, deadline)
        raise


def open_connection(
    vault_root: Path, *, check_same_thread: bool = True,
    check: request_budget.ReadCheckpoint | None = None,
) -> sqlite3.Connection:
    """Open (creating if absent) the governance sidecar with its schema in place."""
    if check is not None:
        check()
    deadline = check.budget.deadline if check is not None else None

    def attempt() -> sqlite3.Connection:
        opened: sqlite3.Connection | None = None
        try:
            with (
                reserved_paths._subsystem_authority_scope("governance.store"),
                reserved_paths._identity_coordination_scope(
                    vault_root, descriptor_ids=("governance-store",), deadline=deadline,
                ),
            ):
                path = sidecar_path(vault_root)
                with reserved_paths._sqlite_owner_target_scope(
                    vault_root, path, "governance-store", create=True,
                ) as retained_path:
                    opened = _open_connection_retained(
                        vault_root, retained_path, check_same_thread=check_same_thread, check=check,
                    )
            return opened
        except BaseException:
            if opened is not None:
                opened.close()
            raise

    conn: sqlite3.Connection | None = None
    try:
        # The open waits for no SQLite lock while it holds the domain, which every other write open of this store
        # needs (reads take none). An unbounded open waits here instead, between attempts, with the domain released.
        # A bounded one makes one attempt: its caller waits outside the locks of its own
        # (`receipts._admitted_receipt_writer`).
        conn = attempt() if check is not None else _attempts_outside_the_guard(None, 5, attempt)
        if check is not None:
            check()
        return conn
    except BaseException as exc:
        if conn is not None:
            conn.close()
        if isinstance(exc, Exception):
            _stop_contended_read(exc, deadline)
        raise


def open_authorization_session_connection(
    vault_root: Path,
    *,
    check_same_thread: bool = True,
) -> sqlite3.Connection:
    """Open an existing exact-v4 store for session lifecycle DML only.

    This opener never creates or migrates a sidecar. Ordinary v3 openers remain
    unchanged; only the explicit offline coordinator may perform the v3-to-v4
    transition before this boundary becomes available.
    """
    with reserved_paths._subsystem_authority_scope("governance.store"):
        with reserved_paths._identity_coordination_scope(
            vault_root,
            descriptor_ids=("governance-store",),
        ):
            path = sidecar_path(vault_root)
            with reserved_paths._sqlite_owner_target_scope(
                vault_root,
                path,
                "governance-store",
                create=False,
            ) as retained_path:
                connection = sqlite3.connect(
                    f"{retained_path.as_uri()}?mode=rw",
                    uri=True,
                    check_same_thread=check_same_thread,
                )
                try:
                    from . import schema_v4

                    version = int(
                        connection.execute("PRAGMA user_version").fetchone()[0]
                    )
                    if version != schema_v4.SCHEMA_USER_VERSION:
                        raise UnsupportedGovernanceSchema(
                            "authorization sessions require an existing exact-v4 store"
                        )
                    sidecar_store.overwrite_deleted(connection)
                    connection.execute("PRAGMA synchronous=FULL")
                    connection.execute("PRAGMA busy_timeout=5000")
                    reserved_paths._publish_sqlite_owner_family(
                        vault_root,
                        path,
                        "governance-store",
                        connection,
                    )
                    return connection
                except BaseException:
                    connection.close()
                    raise


def open_active_governance_read_connection(
    vault_root: Path, *, deadline: float | None = None,
) -> sqlite3.Connection:
    """Open one existing exact-v4 activation store as a pinned read source.

    The caller starts an explicit SQLite read transaction before sampling the
    active tuple.  Legacy stores are reported distinctly so the staged rollout
    can retain the current v3 reader until the external schema fence is active.
    """

    try:
        initial = _acquire_policy_read(vault_root, observe_legacy=False, deadline=deadline)
    except FileNotFoundError as exc:
        raise UnsupportedGovernanceSchema("active governance store is absent") from exc
    assert initial.connection is not None
    return initial.connection


def open_authorization_session_read_connection(vault_root: Path) -> sqlite3.Connection:
    """Pin the existing v4 session store when the authority read has a deadline."""
    deadline = _read_deadline()
    if deadline is None:
        return open_authorization_session_connection(vault_root)
    connection = open_active_governance_read_connection(vault_root, deadline=deadline)
    try:
        connection.execute("BEGIN")
        # Take the read snapshot before a lifecycle check can translate a busy read into a refusal.
        connection.execute("PRAGMA user_version").fetchone()
        request_budget.checkpoint()
        return connection
    except BaseException as error:
        connection.close()
        if isinstance(error, Exception):
            _stop_contended_read(error, deadline)
        raise


@dataclass(frozen=True)
class _InitialPolicyRead:
    connection: sqlite3.Connection | None = None
    observation: dict[str, object] | None = None


_RECEIPT_POLICY_GUARD: ContextVar[tuple[Path, sqlite3.Connection] | None] = ContextVar(
    "exomem_receipt_policy_guard", default=None,
)


@contextmanager
def receipt_policy_guard(vault_root: Path, connection: sqlite3.Connection):
    """Read the empty legacy policy guard through the receipt's owned transaction."""
    token = _RECEIPT_POLICY_GUARD.set((Path(vault_root).resolve(), connection))
    try:
        yield
    finally:
        _RECEIPT_POLICY_GUARD.reset(token)


def receipt_policy_connection(vault_root: Path) -> sqlite3.Connection | None:
    """The receipt's own transaction while it admits a disclosure of this vault, else None.

    A release that compares its policy stamp at that cutoff reads it here, never through a second
    connection to the store that the receipt holds.
    """
    guard = _RECEIPT_POLICY_GUARD.get()
    return guard[1] if guard is not None and guard[0] == Path(vault_root).resolve() else None


def _receipt_guard_observation(vault_root: Path, *, require_clear: bool = False) -> dict[str, object] | None:
    guard = _RECEIPT_POLICY_GUARD.get()
    if guard is None or guard[0] != Path(vault_root).resolve():
        return None
    connection = guard[1]
    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if not connection.in_transaction or version > SCHEMA_USER_VERSION:
        # An enrolled policy cannot qualify as an empty legacy policy.
        raise UnsupportedGovernanceSchema("receipt admission requires the empty legacy policy")
    return _guard_generation_observation(connection, version, require_clear=require_clear)


def clear_legacy_policy_guard(vault_root: Path) -> dict[str, object] | None:
    """Name a clear legacy guard without opening or interpreting active policy."""
    if (observed := _receipt_guard_observation(vault_root, require_clear=True)) is not None:
        return observed if observed["state"] == "clear" else None
    if not sidecar_path(vault_root).exists():
        return {"state": "clear", "generation": "absent", "event_ids": ()}
    initial = _acquire_policy_read(vault_root, observe_legacy=True, deadline=_read_deadline(), require_clear=True)
    if initial.connection is not None:
        initial.connection.close()
        return None
    return initial.observation if initial.observation is not None and initial.observation["state"] == "clear" else None


def release_guard_state(vault_root: Path) -> str:
    """The guard's state (clear, pending or blocked) at a release decision, or inside the release's receipt.

    Only the state, never the generation: a receipt can create the sidecar, which moves the generation
    and changes no policy. A store that cannot be read is blocked, as `policy.load` reads it.
    """
    from . import schema_v4

    try:
        connection = receipt_policy_connection(vault_root)
        if connection is not None:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            return str(_guard_generation_observation(connection, version, require_clear=True)["state"])
        if not sidecar_path(vault_root).exists():
            return "clear"
        initial = _acquire_policy_read(vault_root, observe_legacy=True, deadline=_read_deadline(), require_clear=True)
        if initial.connection is None:
            return str(initial.observation["state"])
        with closing(initial.connection) as connection:
            connection.execute("BEGIN")
            return str(_guard_generation_observation(
                connection, schema_v4.SCHEMA_USER_VERSION, require_clear=True)["state"])
    except (OSError, RuntimeError, sqlite3.Error):
        return "blocked"


def _initial_policy_read(vault_root: Path) -> _InitialPolicyRead:
    """Discriminate v4, legacy, or absence in one non-creating acquisition."""
    if (observed := _receipt_guard_observation(vault_root)) is not None:
        return _InitialPolicyRead(observation=observed)
    if not sidecar_path(vault_root).exists():
        return _InitialPolicyRead()
    return _acquire_policy_read(vault_root, observe_legacy=True, deadline=_read_deadline())


def _read_deadline() -> float | None:
    check = request_budget.current_checkpoint()
    if check is None:
        return None
    check()
    return check.budget.deadline


class GovernanceStoreBusy(request_budget.ReadBudgetExhausted):
    """A bounded read or receipt that the lock of another write on the governance store kept out."""


class LineageUnsettled(GovernanceStoreBusy):
    """A filtering read under a class policy while the store cannot prove sensitivity lineage for the vault.

    It takes the retry outcome of `GovernanceStoreBusy`, so no route serves a partial answer in its place.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _BoundedReadConnection(sqlite3.Connection):
    """A read connection whose lock waits together end at the read's deadline.

    SQLite bounds each busy wait on its own and does not call the progress handler (`_interrupt_at_deadline`) during
    one, so each statement first cuts that bound to what remains.
    """

    deadline: float | None = None

    def execute(self, sql, parameters=(), /):
        if self.deadline is not None:
            super().execute(f"PRAGMA busy_timeout={int(max(0.0, self.deadline - time.monotonic()) * 1000)}")
        return super().execute(sql, parameters)


#: The first and the longest pause between two attempts to read past a write's lock. They double, as SQLite's own busy
#: handler paces its retries.
_LOCK_PAUSE_SECONDS = (0.001, 0.05)


@contextmanager
def _unguarded_read_target(vault_root: Path, path: Path) -> Iterator[Path]:
    """Retain the sidecar's identity across one read-only, non-creating open that takes no identity domain.

    A read that took the domain queued every other read, and every write, behind each domain holder, and a holder's wait
    on SQLite then failed the reads. The identity check around the open (`_sqlite_owner_target_scope`) is what keeps a
    read from a replaced file, and a replaced file raises `SqliteTargetChanged`, which the read tries again.
    """
    with reserved_paths._subsystem_authority_scope("governance.store"):
        with reserved_paths._sqlite_owner_target_scope(
            vault_root, path, "governance-store", create=False, read_only=True,
        ) as retained_path:
            yield retained_path


def _connect_read(uri: str) -> _BoundedReadConnection:
    """Open a read-only connection that waits for no lock inside the open.

    A read that waited there for a write's lock would hold the open for that whole wait, a read queued for the store
    thread included. So the read waits between attempts instead (`_attempts_outside_the_guard`), and its statements
    after the open wait as `_wait_for_locks_after_the_guard` sets.
    """
    return sqlite3.connect(uri, uri=True, timeout=0, factory=_BoundedReadConnection)


def _queued_read() -> bool:
    check = request_budget.current_checkpoint()
    return check is not None and check.queued


def _locked_out(error: BaseException) -> bool:
    """Whether a write's lock on the store kept this statement out."""
    code = (getattr(error, "sqlite_errorcode", 0) & 0xFF) if isinstance(error, sqlite3.Error) else 0
    return code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _attempts_outside_the_guard(deadline: float | None, unbounded: float, attempt: Callable[[], _Read]) -> _Read:
    """Return what ``attempt`` returns, trying again while a write's lock or a replaced sidecar keeps it out.

    ``attempt`` holds no lock while it waits (`_connect_read`; a write's open holds the identity domain only while it
    makes no wait). The wait is between attempts: until the deadline, else for ``unbounded`` seconds. A bounded read
    queued for the store thread makes one attempt, so it never holds that thread and the writes queued behind it
    (``request_budget.ReadCheckpoint.queued``).
    """
    until = time.monotonic() + unbounded if deadline is None else deadline
    pause = _LOCK_PAUSE_SECONDS[0]
    while True:
        try:
            return attempt()
        except (sqlite3.Error, reserved_paths.SqliteTargetChanged) as error:
            if not (_locked_out(error) or isinstance(error, reserved_paths.SqliteTargetChanged)) or (
                deadline is not None and _queued_read()
            ):
                raise
            time.sleep(max(0.0, min(pause, until - time.monotonic())))
            if time.monotonic() >= until:
                raise  # the lock outlasted the read: it reports the lock, never a deadline met mid-attempt
        pause = min(2 * pause, _LOCK_PAUSE_SECONDS[1])


def _wait_for_locks_after_the_guard(
    connection: _BoundedReadConnection, deadline: float | None, unbounded: float,
) -> None:
    """Let the statements that the read runs after the guard wait for a write's lock: until the read's deadline, else
    ``unbounded`` seconds each. A bounded read queued for the store thread still waits for none."""
    if deadline is None:
        connection.execute(f"PRAGMA busy_timeout={int(unbounded * 1000)}")
    elif not _queued_read():
        connection.deadline = deadline


def _stop_contended_read(error: BaseException, deadline: float | None) -> None:
    if deadline is None:
        return
    if (_locked_out(error)
            or isinstance(error, (reserved_paths.SqliteIdentityBusyError, reserved_paths.SqliteTargetChanged))
            or isinstance(error, OpError) and error.code == "MUTATION_BUSY"):
        raise GovernanceStoreBusy() from None
    if time.monotonic() >= deadline:
        raise request_budget.ReadBudgetExhausted() from None


def _interrupt_at_deadline(connection: sqlite3.Connection, deadline: float | None) -> None:
    if deadline is not None:
        connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1_000)


def _acquire_policy_read(
    vault_root: Path, *, observe_legacy: bool, deadline: float | None = None, require_clear: bool = False,
) -> _InitialPolicyRead:
    version: int | None = None

    def attempt() -> _InitialPolicyRead:
        nonlocal version
        connection: sqlite3.Connection | None = None
        observation = None
        version = None
        # Scope exit can refuse the opened target, so cleanup encloses every scope.
        try:
            with _unguarded_read_target(vault_root, sidecar_path(vault_root)) as retained_path:
                connection = _connect_read(f"{retained_path.as_uri()}?mode=ro")
                _interrupt_at_deadline(connection, deadline)
                from . import schema_v4

                version = int(
                    connection.execute("PRAGMA user_version").fetchone()[0]
                )
                if version != schema_v4.SCHEMA_USER_VERSION and not observe_legacy:
                    raise UnsupportedGovernanceSchema(
                        "active governance requires an existing exact-v4 store"
                    )
                connection.execute("PRAGMA query_only=ON")
                if version != schema_v4.SCHEMA_USER_VERSION:
                    observation = _guard_generation_observation(connection, version, require_clear=require_clear)
                    connection.close()
                    connection = None
                else:
                    _wait_for_locks_after_the_guard(connection, deadline, 0.05)
            return _InitialPolicyRead(connection, observation)
        except BaseException:
            if connection is not None:
                connection.close()
            raise

    try:
        return _attempts_outside_the_guard(deadline, 5, attempt)
    except BaseException as exc:
        if isinstance(exc, Exception):
            _stop_contended_read(exc, deadline)
        if (
            observe_legacy
            and version is not None
            and version != 4
            and isinstance(exc, (RuntimeError, sqlite3.Error, OSError))
        ):
            return _InitialPolicyRead(
                observation={
                    "state": "blocked",
                    "generation": f"unreadable:{type(exc).__name__}",
                    "event_ids": (),
                }
            )
        raise


def authorization_session_schema_version(vault_root: Path, *, refuse_unfinished: bool = False) -> int | None:
    """Return exact v3/v4 for an existing protected store, never creating one.

    ``None`` means the store is not there yet: no sidecar exists at the bound path, or one exists at
    ``user_version`` 0, the state `open_connection` leaves between creating and migrating it.  A
    sidecar that exists but cannot be read as exact v3 or v4 -- a denied open,
    a lease-scope failure, a directory in its place, a version this release
    does not know -- raises `GovernanceStoreUnreadable`: as
    `GovernanceStoreNewerSchema` for a version above v4, and as
    `GovernanceStoreContended` when a lock outlasted the read's wait.
    Callers that must keep treating both as "unavailable" use
    `authorization_session_schema_version_if_readable`.  With ``refuse_unfinished``, a file at
    ``user_version`` 0 that already holds a table is unreadable too: it is not a new store.
    """

    path = sidecar_path(Path(vault_root))
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise GovernanceStoreUnreadable from None
    connection: sqlite3.Connection | None = None
    try:
        connection, version = _open_existing_read_connection(vault_root)
        return version
    except _UnfinishedStore:
        if refuse_unfinished:
            raise GovernanceStoreUnreadable from None
        return None
    except FileNotFoundError:
        return None  # the file went, or was still being created, since the lstat above
    except UnsupportedGovernanceSchema as error:
        from . import schema_v4

        if error.version is not None and error.version > schema_v4.SCHEMA_USER_VERSION:
            raise GovernanceStoreNewerSchema from None
        raise GovernanceStoreUnreadable from None
    except sqlite3.Error as error:
        if _locked_out(error):
            raise GovernanceStoreContended from None
        raise GovernanceStoreUnreadable from None
    except (OSError, RuntimeError):
        raise GovernanceStoreUnreadable from None
    finally:
        if connection is not None:
            connection.close()


def authorization_session_schema_version_if_readable(vault_root: Path) -> int | None:
    """Read the schema version tolerantly: an unreadable store reads as absent.

    This is the pre-classification reading. Serving and readiness callers stay
    fail-closed on ``None`` and must not learn a new exception; only the hosted
    migration runner distinguishes absent from unreadable.
    """

    try:
        return authorization_session_schema_version(vault_root)
    except GovernanceStoreUnreadable:
        return None


def _schema_migration_barrier(point: str) -> None:
    """Test seam after the only durable database effect."""

    del point


def _v3_snapshot_digest(connection: sqlite3.Connection) -> str:
    snapshot = sqlite3.connect(":memory:")
    try:
        connection.backup(snapshot)
        snapshot.execute("VACUUM")
        serialized = snapshot.serialize()
    finally:
        snapshot.close()
    # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
    domain = b"exomem.governance-v3-snapshot.v1"
    return hashlib.sha256(
        domain + len(serialized).to_bytes(8, "big") + serialized
    ).hexdigest()


def canonical_uncommitted_v3_digest(connection: sqlite3.Connection) -> str:
    """Digest a held uncommitted v3 transform through SQLite's backup boundary.

    ``deserialize(...); VACUUM`` is not an equivalent proof: it bypasses the
    source connection's SQLite snapshot semantics.  Keep the clone/backup
    sequence explicit so rollback D0 is derived from the actual held database.
    """
    from . import schema_v4

    schema_v4.require_exact_v3_connection(connection)
    source = sqlite3.connect(":memory:")
    snapshot = sqlite3.connect(":memory:")
    try:
        serialized_source = connection.serialize()
        if (
            len(serialized_source) < 100
            or serialized_source[:16] != b"SQLite format 3\x00"
        ):
            raise schema_v4.SchemaV4Error("schema v3 migration source is unavailable")
        journal_versions = serialized_source[18:20]
        if journal_versions == b"\x02\x02":
            serialized_source = (
                serialized_source[:18] + b"\x01\x01" + serialized_source[20:]
            )
        elif journal_versions != b"\x01\x01":
            raise schema_v4.SchemaV4Error("schema v3 migration source is unavailable")
        source.deserialize(serialized_source)
        schema_v4.require_exact_v3_connection(source)
        source.backup(snapshot)
        snapshot.execute("VACUUM")
        serialized = snapshot.serialize()
    finally:
        snapshot.close()
        source.close()
    # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
    domain = b"exomem.governance-v3-snapshot.v1"
    return hashlib.sha256(
        domain + len(serialized).to_bytes(8, "big") + serialized
    ).hexdigest()


def _commit_enrolled_v3_store(
    vault_root: Path,
    *,
    seed: MigrationSeed,
    expected_source_store_digest: str,
    now: int,
    source_recheck: Callable[[], None] | None = None,
    expected_custody: AuthorizationCustody | None = None,
) -> tuple[VerifiedActiveGovernanceState, AuthorizationCustody]:
    """Commit one pre-enrolled exact-v3 store to its exact v4 target.

    This is the filesystem-backed offline database transaction. It verifies the
    authenticated serving membership is wholly drained at schema v3 before the
    first database effect. External membership publication remains the custody
    owner's separate responsibility after this transaction has verified its v4
    target.
    """

    from .. import writer_lease
    from . import authorization_custody, policy, schema_v4

    root = Path(vault_root)
    path = sidecar_path(root)
    if (
        not isinstance(expected_source_store_digest, str)
        or len(expected_source_store_digest) != 64
        or any(
            character not in "0123456789abcdef"
            for character in expected_source_store_digest
        )
    ):
        raise schema_v4.SchemaV4Error("migration source store digest is invalid")
    with reserved_paths._subsystem_authority_scope("governance.store"):
        with reserved_paths._identity_coordination_scope(
            root,
            descriptor_ids=("governance-store",),
        ):
            with reserved_paths._sqlite_owner_target_scope(
                root,
                path,
                "governance-store",
                create=False,
            ) as retained_path:
                connection = sqlite3.connect(
                    f"{retained_path.as_uri()}?mode=rw",
                    uri=True,
                )
                try:
                    sidecar_store.overwrite_deleted(connection)
                    connection.execute("PRAGMA synchronous=FULL")
                    connection.execute("PRAGMA busy_timeout=0")
                    reserved_paths._publish_sqlite_owner_family(
                        root,
                        path,
                        "governance-store",
                        connection,
                    )
                    version = int(
                        connection.execute("PRAGMA user_version").fetchone()[0]
                    )
                    if version == SCHEMA_USER_VERSION:
                        schema_v4.require_exact_v3_connection(connection)
                    elif version == schema_v4.SCHEMA_USER_VERSION:
                        schema_v4.require_exact_v4_connection(connection)
                    else:
                        raise UnsupportedGovernanceSchema(
                            "explicit governance migration requires exact schema v3 or v4"
                        )

                    target = schema_v4.migration_target(seed)
                    load_custody = authorization_custody.load_authorization_custody
                    custody = load_custody(
                        root,
                        now=now,
                    )
                    if expected_custody is not None and custody != expected_custody:
                        raise authorization_custody.AuthorizationCustodyUnavailable
                    control = custody.control
                    if (
                        not control.governance_enrolled
                        or control.activation_store_id != target.activation_store_id
                        or control.activation_epoch != target.activation_epoch
                        or control.activation_state_digest
                        != target.activation_state_digest
                        or control.logical_vault_id != target.logical_vault_id
                    ):
                        raise authorization_custody.AuthorizationCustodyUnavailable
                    if version == SCHEMA_USER_VERSION and (
                        custody.serving_membership is None
                        or custody.local_replica_id is None
                        or not custody.serving_membership.replicas
                        or any(
                            replica.state != "DRAINING"
                            or replica.schema_version != SCHEMA_USER_VERSION
                            or not replica.issuance_stopped
                            or not replica.no_in_flight
                            for replica in custody.serving_membership.replicas
                        )
                    ):
                        raise authorization_custody.AuthorizationCustodyUnavailable
                    if version == SCHEMA_USER_VERSION and (
                        _v3_snapshot_digest(connection) != expected_source_store_digest
                    ):
                        raise schema_v4.SchemaV4Error(
                            "migration source store changed after owner review"
                        )

                    before = None
                    if version == SCHEMA_USER_VERSION:
                        before = policy.observe_authoring_snapshot(root)
                        if (
                            before is None
                            or before.documents != seed.policy.source_documents
                            or before.source_fingerprint
                            != seed.policy.source_fingerprint
                            or before.conflict_set_digest
                            != seed.policy.conflict_digest
                        ):
                            raise schema_v4.SchemaV4Error(
                                "migration policy workspace does not match the reviewed seed"
                            )

                    try:
                        fenced = writer_lease.advance_configured_schema_fence(
                            source_schema_version=SCHEMA_USER_VERSION,
                            target_schema_version=schema_v4.SCHEMA_USER_VERSION,
                        )
                    except writer_lease.OpError:
                        raise authorization_custody.AuthorizationCustodyUnavailable from None
                    if fenced is not None:
                        _schema_migration_barrier("after_schema_fence")

                    result = schema_v4.migrate_v3_connection(connection, seed)
                    reserved_paths._publish_sqlite_owner_family(
                        root,
                        path,
                        "governance-store",
                        connection,
                    )
                    _schema_migration_barrier("after_store_commit")
                    if fenced is not None:
                        try:
                            confirmed_fence = (
                                writer_lease.require_configured_schema_fence(
                                    schema_v4.SCHEMA_USER_VERSION
                                )
                            )
                        except writer_lease.OpError:
                            raise authorization_custody.AuthorizationCustodyUnavailable from None
                        if confirmed_fence != fenced:
                            raise authorization_custody.AuthorizationCustodyUnavailable
                    active = schema_v4.load_active_policy(
                        connection,
                        expected_logical_vault_id=target.logical_vault_id,
                        expected_activation_store_id=target.activation_store_id,
                        expected_activation_epoch=target.activation_epoch,
                        expected_activation_state_digest=(
                            target.activation_state_digest
                        ),
                    ).active
                    if (
                        result.schema_version != schema_v4.SCHEMA_USER_VERSION
                        or result.activation_store_id != target.activation_store_id
                        or result.activation_state_digest
                        != target.activation_state_digest
                        or active != target
                    ):
                        raise schema_v4.SchemaV4Error(
                            "migration result does not match the enrolled target"
                        )
                    if before is not None:
                        after = policy.observe_authoring_snapshot(root)
                        if after != before:
                            raise schema_v4.SchemaV4Error(
                                "migration policy workspace changed during commit"
                            )
                    if source_recheck is not None:
                        source_recheck()
                finally:
                    connection.close()

    return active, custody


def commit_enrolled_v3_store(
    vault_root: Path,
    *,
    seed: MigrationSeed,
    expected_source_store_digest: str,
    now: int,
    expected_custody: AuthorizationCustody,
    source_recheck: Callable[[], None] | None = None,
) -> VerifiedActiveGovernanceState:
    """Commit an enrolled target without any external custody publication."""

    active, _custody = _commit_enrolled_v3_store(
        vault_root,
        seed=seed,
        expected_source_store_digest=expected_source_store_digest,
        now=now,
        source_recheck=source_recheck,
        expected_custody=expected_custody,
    )
    return active




def migrate_enrolled_v3_store(
    vault_root: Path,
    *,
    seed: MigrationSeed,
    expected_source_store_digest: str,
    now: int,
    source_recheck: Callable[[], None] | None = None,
) -> VerifiedActiveGovernanceState:
    """Commit and complete the existing standalone v3-to-v4 migration."""

    from . import authorization_custody

    root = Path(vault_root)
    with (
        reserved_paths._subsystem_authority_scope("governance.store"),
        reserved_paths._identity_coordination_scope(
            root,
            descriptor_ids=("governance-store",),
        ),
    ):
        active, custody = _commit_enrolled_v3_store(
            root,
            seed=seed,
            expected_source_store_digest=expected_source_store_digest,
            now=now,
            source_recheck=source_recheck,
        )
        verified = authorization_custody.complete_standalone_v4_migration(
            root,
            target=active,
            now=now,
        )
        if (
            verified.keyring != custody.keyring
            or verified.control.logical_vault_id != active.logical_vault_id
            or verified.control.activation_store_id != active.activation_store_id
            or verified.control.activation_epoch != active.activation_epoch
            or verified.control.activation_state_digest != active.activation_state_digest
            or verified.control.serving_membership_epoch != 2
        ):
            raise authorization_custody.AuthorizationCustodyUnavailable
    return active


def _open_connection_retained(
    vault_root: Path,
    path: Path,
    *,
    check_same_thread: bool,
    check: request_budget.ReadCheckpoint | None,
) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    # timeout=0 for the whole open, which runs under the identity domain: a lock waits in `open_connection`, outside it.
    conn = sqlite3.connect(path, check_same_thread=check_same_thread, timeout=0)
    try:
        with request_budget.checking(check), request_budget.locked(_INITIALIZED_SIDECARS_LOCK):
            state = _connection_state(conn, path)
            cached = _INITIALIZED_SIDECARS.get(path)
            if cached == state:
                # WAL mode persists. Apply handle-local settings without
                # repeating journal negotiation or DDL on each receipt.
                sidecar_store.overwrite_deleted(conn)
                conn.execute("PRAGMA synchronous=FULL")
                _INITIALIZED_SIDECARS.move_to_end(path)
            else:
                sidecar_store.apply_sidecar_pragmas(conn)
                conn.execute("PRAGMA busy_timeout=0")  # `apply_sidecar_pragmas` sets 5000
                conn.execute("PRAGMA synchronous=FULL")
                if int(conn.execute("PRAGMA user_version").fetchone()[0]) == _STORE_IN_CREATION:
                    # A new file gets its schema in one transaction: a read sees no table or the whole schema.
                    conn.execute("BEGIN IMMEDIATE")
                _migrate(conn)
                if int(conn.execute("PRAGMA user_version").fetchone()[0]) <= SCHEMA_USER_VERSION:
                    sidecar_store.ensure_meta_table(conn, DATA_TABLE, "governance")
                    conn.commit()
                state = _connection_state(conn, path)
                # A WAL switch that a reader's shared lock refused (`apply_sidecar_pragmas` swallows its BUSY under
                # timeout=0) leaves rollback mode, where reads and writes block each other: never cache it, so the
                # next open negotiates WAL again instead of keeping rollback mode for the process.
                if reusable_state(state):
                    _INITIALIZED_SIDECARS[path] = state
                    _INITIALIZED_SIDECARS.move_to_end(path)
                    while len(_INITIALIZED_SIDECARS) > _INITIALIZED_SIDECARS_MAX:
                        _INITIALIZED_SIDECARS.popitem(last=False)
        reserved_paths._publish_sqlite_owner_family(
            vault_root,
            path,
            "governance-store",
            conn,
        )
        conn.execute("PRAGMA busy_timeout=5000")  # the caller's statements wait for a lock, outside the domain
        return conn
    except BaseException:
        conn.close()
        raise


def reusable_state(state: tuple[int, int, int, int, int, str]) -> bool:
    """Whether a cached open of the store may be reused: only in WAL mode. A WAL switch that a reader's shared lock
    refused leaves rollback mode, where reads and writes block each other; reusing that open would keep it."""
    return state[-1] == "wal"


def _connection_state(
    conn: sqlite3.Connection, path: Path
) -> tuple[int, int, int, int, int, str]:
    """Identity + live schema state; DML does not invalidate this fast path."""
    stat_result = path.stat()
    user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    schema_version = int(conn.execute("PRAGMA schema_version").fetchone()[0])
    journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    return (
        os.getpid(),
        int(stat_result.st_dev),
        int(stat_result.st_ino),
        user_version,
        schema_version,
        journal_mode,
    )


def _migrate(conn: sqlite3.Connection) -> None:
    """Apply known sidecar migrations without ever lowering a newer version."""
    version = stored = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version < 1:
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {DATA_TABLE} ("
            "fingerprint TEXT PRIMARY KEY, snapshot TEXT NOT NULL, compiled_at REAL NOT NULL)"
        )
        version = 1
    if version < 2:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS receipt_instance "
            "(singleton INTEGER PRIMARY KEY CHECK (singleton = 1), instance_id TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS receipts_head ("
            "instance_id TEXT PRIMARY KEY, durable_seq INTEGER NOT NULL, durable_hash TEXT NOT NULL, "
            "observed_seq INTEGER NOT NULL, observed_hash TEXT NOT NULL, "
            "path TEXT NOT NULL DEFAULT '', byte_offset INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS receipt_secrets ("
            "name TEXT PRIMARY KEY, value BLOB NOT NULL)"
        )
        version = 2
    if version == 2:
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {DATA_TABLE} ("
            "fingerprint TEXT PRIMARY KEY, snapshot TEXT NOT NULL, compiled_at REAL NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS receipt_instance "
            "(singleton INTEGER PRIMARY KEY CHECK (singleton = 1), instance_id TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS receipts_head ("
            "instance_id TEXT PRIMARY KEY, durable_seq INTEGER NOT NULL, durable_hash TEXT NOT NULL, "
            "observed_seq INTEGER NOT NULL, observed_hash TEXT NOT NULL, "
            "path TEXT NOT NULL DEFAULT '', byte_offset INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS receipt_secrets ("
            "name TEXT PRIMARY KEY, value BLOB NOT NULL)"
        )
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(receipts_head)")}
        if "path" not in columns:
            conn.execute("ALTER TABLE receipts_head ADD COLUMN path TEXT NOT NULL DEFAULT ''")
        if "byte_offset" not in columns:
            conn.execute(
                "ALTER TABLE receipts_head ADD COLUMN byte_offset INTEGER NOT NULL DEFAULT 0"
            )
    if version < 3:
        _migrate_v3(conn)
        version = 3
    elif version == 3:
        _migrate_v3(conn)
        _add_column(
            conn,
            "governance_session_grants",
            "membership_manifest TEXT NOT NULL DEFAULT '[]'",
        )
        _add_column(
            conn,
            "governance_session_grants",
            "policy_fingerprint TEXT NOT NULL DEFAULT ''",
        )
    if version <= SCHEMA_USER_VERSION and version != stored:
        # A write even when it changes nothing, and its lock wait is the one that held the identity domain for 5 s.
        conn.execute(f"PRAGMA user_version = {version}")


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _add_column(conn: sqlite3.Connection, table: str, declaration: str) -> None:
    name = declaration.split()[0]
    if name not in _columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {declaration}")


def _migrate_v3(conn: sqlite3.Connection) -> None:
    """Install the complete governance-authoring schema in one owned step."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS withhold_tokens ("
        "jti TEXT PRIMARY KEY, audience TEXT NOT NULL, max_level INTEGER NOT NULL, "
        "fingerprints TEXT NOT NULL, paths TEXT NOT NULL, expires_at INTEGER NOT NULL, "
        "minted_at REAL NOT NULL, consumed_at REAL)"
    )
    _add_column(conn, "withhold_tokens", "authorization_session TEXT NOT NULL DEFAULT ''")
    _add_column(conn, "withhold_tokens", "purpose TEXT")
    _add_column(conn, "withhold_tokens", "org_ceiling INTEGER NOT NULL DEFAULT 6")
    _add_column(conn, "withhold_tokens", "status TEXT NOT NULL DEFAULT 'active'")
    _add_column(conn, "withhold_tokens", "prepared_event_id TEXT")

    conn.execute(
        "CREATE TABLE IF NOT EXISTS governance_proposals ("
        "proposal_id TEXT PRIMARY KEY, created_at REAL NOT NULL, expires_at REAL NOT NULL, "
        "proposal_json TEXT NOT NULL, fingerprint_at_propose TEXT NOT NULL, "
        "membership_manifest TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', "
        "reserved_event_id TEXT, attempt_no INTEGER NOT NULL DEFAULT 0, "
        "attempt_nonce TEXT, spent_at REAL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS governance_operation_journals ("
        "event_id TEXT PRIMARY KEY, operation TEXT NOT NULL, causation_id TEXT NOT NULL, "
        "authorization_session TEXT, principal_id TEXT NOT NULL, phase TEXT NOT NULL, "
        "direction TEXT NOT NULL, prior_digest TEXT NOT NULL, prepared_digest TEXT NOT NULL, "
        "final_digest TEXT NOT NULL, affected_ids TEXT NOT NULL, "
        "required_child_intents TEXT NOT NULL, required_child_terminals TEXT NOT NULL, "
        "proposal_id TEXT, attempt_no INTEGER, marker_required INTEGER NOT NULL DEFAULT 0, "
        "created_at REAL NOT NULL, updated_at REAL NOT NULL, blocked_reason TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS governance_operation_components ("
        "event_id TEXT NOT NULL, phase TEXT NOT NULL, ordinal INTEGER NOT NULL, "
        "component_kind TEXT NOT NULL, component_key TEXT NOT NULL, "
        "value_json TEXT NOT NULL, value_hash TEXT NOT NULL, status TEXT NOT NULL, "
        "PRIMARY KEY(event_id, phase, ordinal), "
        "FOREIGN KEY(event_id) REFERENCES governance_operation_journals(event_id))"
    )
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS governance_components_no_update "
        "BEFORE UPDATE ON governance_operation_components BEGIN "
        "SELECT RAISE(ABORT, 'governance operation components are immutable'); END"
    )
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS governance_components_no_delete "
        "BEFORE DELETE ON governance_operation_components BEGIN "
        "SELECT RAISE(ABORT, 'governance operation components are immutable'); END"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS governance_session_grants ("
        "grant_id TEXT PRIMARY KEY, authorization_session TEXT NOT NULL, "
        "audience TEXT NOT NULL, purpose TEXT, ceiling INTEGER NOT NULL, "
        "paths TEXT NOT NULL, fingerprints TEXT NOT NULL, token_jti TEXT NOT NULL, "
        "status TEXT NOT NULL, prepared_event_id TEXT, created_at REAL NOT NULL, "
        "expires_at REAL NOT NULL, revoked_at REAL, "
        "membership_manifest TEXT NOT NULL DEFAULT '[]', "
        "policy_fingerprint TEXT NOT NULL DEFAULT '')"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS governance_session_purpose ("
        "authorization_session TEXT PRIMARY KEY, principal_id TEXT NOT NULL, "
        "purpose TEXT NOT NULL, status TEXT NOT NULL, prepared_event_id TEXT, "
        "created_at REAL NOT NULL, expires_at REAL NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS governance_session_purpose_staging ("
        "event_id TEXT PRIMARY KEY, authorization_session TEXT NOT NULL, "
        "principal_id TEXT NOT NULL, purpose TEXT NOT NULL, created_at REAL NOT NULL, "
        "expires_at REAL NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS governance_policy_archives ("
        "archive_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, path TEXT NOT NULL, "
        "prior_bytes BLOB, prior_hash TEXT NOT NULL, created_at REAL NOT NULL)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS governance_journals_phase "
        "ON governance_operation_journals(phase)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS governance_grants_session "
        "ON governance_session_grants(authorization_session, audience, status)"
    )


def require_authoring_schema(
    vault_root: Path,
    *,
    supported_versions: tuple[int, ...] = (SCHEMA_USER_VERSION,),
) -> None:
    """Refuse authoring on a schema this release cannot interpret."""
    if (
        type(supported_versions) is not tuple
        or not supported_versions
        or any(type(version) is not int or version < 1 for version in supported_versions)
    ):
        raise ValueError("supported authoring schema versions are invalid")
    conn = open_connection(vault_root)
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()
    if version not in supported_versions:
        raise UnsupportedGovernanceSchema(
            "governance authoring requires schema "
            f"{','.join(f'v{item}' for item in supported_versions)}, found v{version}"
        )


def pinned_component_keys(
    vault_root: Path, *, conn: sqlite3.Connection | None = None
) -> dict[str, frozenset[str]]:
    """Rows referenced by a live recovery journal and therefore not GC-able."""
    path = sidecar_path(vault_root)
    if not path.exists():
        return {}
    owns_connection = conn is None
    active = open_connection(vault_root) if conn is None else conn
    try:
        rows = active.execute(
            "SELECT DISTINCT c.component_kind, c.component_key "
            "FROM governance_operation_components c "
            "JOIN governance_operation_journals j ON j.event_id=c.event_id "
            "WHERE j.phase IN ('allocating', 'pending')"
        ).fetchall()
    finally:
        if owns_connection:
            active.close()
    grouped: dict[str, set[str]] = {}
    for kind, key in rows:
        grouped.setdefault(str(kind), set()).add(str(key))
    return {kind: frozenset(keys) for kind, keys in grouped.items()}


def _delete_expired_except(
    conn: sqlite3.Connection,
    *,
    table: str,
    key_column: str,
    expiry_column: str,
    now: float,
    pinned: frozenset[str],
) -> int:
    if pinned:
        placeholders = ",".join("?" for _ in pinned)
        cursor = conn.execute(
            f"DELETE FROM {table} WHERE {expiry_column} < ? "
            f"AND {key_column} NOT IN ({placeholders})",
            (now, *sorted(pinned)),
        )
    else:
        cursor = conn.execute(f"DELETE FROM {table} WHERE {expiry_column} < ?", (now,))
    return int(cursor.rowcount or 0)


def _retained_v4_policy_components(
    conn: sqlite3.Connection,
) -> tuple[frozenset[str], frozenset[str]]:
    """Return immutable policy-history rows that TTL sweeping cannot retire.

    A spent v4 proposal is the retained semantic/publication history for its
    compiled generation, and its reviewed dependent-grant targets remain part
    of crash recovery evidence.  They are intentionally durable until a later
    schema supplies an equivalent immutable history table.
    """

    proposal_ids: set[str] = set()
    grant_ids: set[str] = set()

    def retain_all_grants() -> None:
        grant_ids.update(
            str(row[0])
            for row in conn.execute(
                "SELECT grant_id FROM governance_session_grants"
            ).fetchall()
        )

    rows = conn.execute(
        "SELECT proposal_id, proposal_json, status, reserved_event_id "
        "FROM governance_proposals WHERE status IN ('pending','spent') "
        "ORDER BY proposal_id"
    ).fetchall()
    for proposal_id, proposal_json, status, reserved_event_id in rows:
        if status == "pending" and reserved_event_id is None:
            continue
        try:
            payload = json.loads(str(proposal_json))
        except json.JSONDecodeError:
            if "exomem.governance-policy-proposal/v" in str(proposal_json):
                proposal_ids.add(str(proposal_id))
                retain_all_grants()
            continue
        binding = payload.get("authority_binding") if isinstance(payload, dict) else None
        schema = binding.get("schema") if isinstance(binding, dict) else None
        # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
        if schema not in {
            "exomem.governance-policy-proposal/v3",
            "exomem.governance-policy-proposal/v4",
            "exomem.governance-policy-proposal/v5",
        }:
            continue
        proposal_ids.add(str(proposal_id))
        dependent = binding.get("dependent_grants", [])
        if not isinstance(dependent, list):
            retain_all_grants()
            continue
        seen_grants: set[str] = set()
        malformed = False
        expected_transition_keys = {
            "grant_id",
            "expected_policy_fingerprint",
            "expected_membership_manifest",
            "target_status",
            "target_policy_fingerprint",
            "target_membership_manifest",
        }
        for transition in dependent:
            grant_id = transition.get("grant_id") if isinstance(transition, dict) else None
            if (
                not isinstance(transition, dict)
                or set(transition) != expected_transition_keys
                or not isinstance(grant_id, str)
                or not grant_id
                or grant_id in seen_grants
            ):
                malformed = True
                break
            seen_grants.add(grant_id)
        if malformed:
            retain_all_grants()
        else:
            grant_ids.update(seen_grants)
    return frozenset(proposal_ids), frozenset(grant_ids)


def sweep_authoring_state(vault_root: Path, *, now: float | None = None) -> int:
    """Physically retire expired tool state while pinning live composites."""
    if not sidecar_path(vault_root).exists():
        return 0
    moment = __import__("time").time() if now is None else float(now)
    conn = open_connection(vault_root)
    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        pinned = pinned_component_keys(vault_root, conn=conn)
        retained_proposals, retained_grants = _retained_v4_policy_components(conn)
        removed = _delete_expired_except(
            conn,
            table="governance_proposals",
            key_column="proposal_id",
            expiry_column="expires_at",
            now=moment,
            pinned=pinned.get("proposal", frozenset()) | retained_proposals,
        )
        grant_pins = pinned.get("grant", frozenset()) | pinned.get(
            "dependent_grant", frozenset()
        ) | retained_grants
        removed += _delete_expired_except(
            conn,
            table="governance_session_grants",
            key_column="grant_id",
            expiry_column="expires_at",
            now=moment,
            pinned=grant_pins,
        )
        removed += _delete_expired_except(
            conn,
            table="governance_session_purpose",
            key_column="authorization_session",
            expiry_column="expires_at",
            now=moment,
            pinned=pinned.get("purpose", frozenset()),
        )
        cursor = conn.execute(
            "DELETE FROM governance_session_purpose_staging WHERE expires_at < ? "
            "AND event_id NOT IN (SELECT event_id FROM governance_operation_journals "
            "WHERE phase IN ('allocating', 'pending'))",
            (moment,),
        )
        removed += int(cursor.rowcount or 0)
        conn.commit()
        return removed
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def active_session_grants(
    vault_root: Path,
    *,
    audience: str,
    authorization_session: str | None,
    rel_path: str,
    purpose: str | None,
    now: float | None = None,
) -> tuple[list[dict[str, object]], str]:
    """Return exact unchanged active grants and their decision identity."""
    if not authorization_session or not sidecar_path(vault_root).exists():
        return [], "no-session-grants"
    # Schema-v3 rows bind paths and a membership snapshot, but do not persist
    # the exact reviewed scope IDs. Re-evaluating current item membership and
    # treating it as a grant binding would let a legacy row authorise sibling
    # scopes it never reviewed. v4 will store that proof; v3 grants are inert.
    del audience, rel_path, purpose, now
    return [], "v3-session-grants-unscoped"


def active_session_purpose(
    vault_root: Path,
    *,
    audience: str,
    authorization_session: str | None,
    now: float | None = None,
) -> str | None:
    """Resolve the live purpose default for one explicit authorization session."""
    if not authorization_session or not sidecar_path(vault_root).exists():
        return None
    moment = __import__("time").time() if now is None else float(now)
    conn = open_readonly_connection(vault_root)
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT purpose FROM governance_session_purpose WHERE authorization_session=? "
            "AND principal_id=? AND status='active' AND expires_at>=?",
            (authorization_session, audience, moment),
        ).fetchone()
    finally:
        conn.close()
    return None if row is None else str(row[0])


_V3_GUARD_TABLES = frozenset(
    {
        "governance_operation_journals",
        "governance_operation_components",
        "governance_proposals",
        "governance_session_grants",
        "governance_session_purpose",
        "governance_session_purpose_staging",
        "governance_policy_archives",
        "withhold_tokens",
    }
)

_V4_GUARD_TABLES = _V3_GUARD_TABLES | frozenset(
    {
        "governance_authorization_sessions",
        "compiled_policy_generations",
        "catalog_generation_descriptors",
        "governance_projection_namespaces",
        "active_governance_tuple",
        "governance_activation_store",
        "governance_schema_migrations",
        "governance_tuple_publications",
        "governance_legacy_authority",
    }
)


def guard_generation_probe(vault_root: Path) -> dict[str, object]:
    """Non-creating read-only seqlock probe for the policy loader."""
    if (observed := _receipt_guard_observation(vault_root)) is not None:
        return observed
    path = sidecar_path(vault_root)
    if not path.exists():
        return {"state": "clear", "generation": "absent", "event_ids": ()}
    deadline = _read_deadline()

    def attempt() -> dict[str, object]:
        with _unguarded_read_target(vault_root, path) as retained_path:
            return _guard_generation_probe_retained(retained_path, deadline=deadline)

    try:
        return _attempts_outside_the_guard(deadline, 0.05, attempt)
    except OpError as exc:
        _stop_contended_read(exc, deadline)
        raise
    except (RuntimeError, sqlite3.Error, OSError) as exc:
        _stop_contended_read(exc, deadline)
        return {
            "state": "blocked",
            "generation": f"unreadable:{type(exc).__name__}",
            "event_ids": (),
        }


def _guard_generation_probe_retained(
    retained_path: Path,
    *,
    deadline: float | None = None,
) -> dict[str, object]:
    conn = _connect_read(f"{retained_path.as_uri()}?mode=ro")
    try:
        _interrupt_at_deadline(conn, deadline)
        conn.execute("PRAGMA query_only=ON")
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        return _guard_generation_observation(conn, version)
    finally:
        conn.close()


def _guard_generation_observation(
    conn: sqlite3.Connection, version: int, *, require_clear: bool = False,
) -> dict[str, object]:
    if version == _STORE_IN_CREATION:
        return {"state": "clear", "generation": "absent", "event_ids": ()}
    if version < SCHEMA_USER_VERSION:
        return {
            "state": "clear",
            "generation": f"legacy:{version}",
            "event_ids": (),
        }
    if version not in {SCHEMA_USER_VERSION, 4}:
        return {
            "state": "blocked",
            "generation": f"unsupported:{version}",
            "event_ids": (),
        }
    # One step, not one per row: sqlite3 releases the GIL around every step, and each release convoys behind busy
    # threads. A read that requires clear reads at most 65 names: the shipped legacy schema has a fixed, small set.
    (names,) = conn.execute(
        "SELECT json_group_array(name) FROM (SELECT name FROM sqlite_master WHERE type='table' LIMIT ?)",
        (65 if require_clear else -1,),
    ).fetchone()
    tables = set(json.loads(names))
    if require_clear and len(tables) > 64:
        return {"state": "blocked", "generation": "structurally-unknown", "event_ids": ()}
    required_tables = (
        _V4_GUARD_TABLES
        if version == 4
        else _V3_GUARD_TABLES - {"governance_session_purpose_staging"}
    )
    if not required_tables <= tables:
        return {
            "state": "blocked",
            "generation": "structurally-unknown",
            "event_ids": (),
        }
    if require_clear and conn.execute(
        "SELECT 1 FROM governance_operation_journals INDEXED BY governance_journals_phase "
        "WHERE phase='pending' LIMIT 1"
    ).fetchone() is not None:
        return {"state": "pending", "generation": "pending", "event_ids": ()}
    pending = [] if require_clear else [
        tuple(row)
        for row in conn.execute(
            "SELECT event_id, operation, prior_digest, prepared_digest, final_digest, "
            "affected_ids, required_child_intents, required_child_terminals, "
            "marker_required, updated_at FROM governance_operation_journals "
            "WHERE phase='pending' ORDER BY event_id"
        )
    ]
    if (
        version == SCHEMA_USER_VERSION
        and "governance_session_purpose_staging" not in tables
        and pending
    ):
        return {
            "state": "blocked",
            "generation": "legacy-open-protocol",
            "event_ids": tuple(str(row[0]) for row in pending),
        }
    schema_generation = int(conn.execute("PRAGMA schema_version").fetchone()[0])
    active = (
        conn.execute(
            "SELECT policy_generation_id, policy_fingerprint, "
            "projector_schema_version, catalog_generation "
            "FROM active_governance_tuple WHERE singleton=1"
        ).fetchone()
        if version == 4
        else None
    )
    activation = (
        conn.execute(
            "SELECT activation_store_id, logical_vault_id, activation_epoch, "
            "activation_state_digest FROM governance_activation_store "
            "WHERE singleton=1"
        ).fetchone()
        if version == 4
        else None
    )
    if version == 4 and (active is None or activation is None):
        return {
            "state": "blocked",
            "generation": "activation-incomplete",
            "event_ids": tuple(str(row[0]) for row in pending),
        }
    generation = hashlib.sha256(
        json.dumps(
            [version, schema_generation, pending, active, activation],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {
        "state": "pending" if pending else "clear",
        "generation": generation,
        "event_ids": tuple(str(row[0]) for row in pending),
    }
