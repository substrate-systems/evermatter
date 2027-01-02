"""The writer lease of a process that brings its own coordinator to the vault store.

Store mode needs a lease coordinator. Two installs have none that a person set up: a Cloud cell, and a
local install whose vault `evermatter init` created without lease settings. Each process of them that
writes the store serves the shipped coordinator app on its own loopback port
(`lease_coordinator.start_embedded`), over one database in the vault's state directory. Every such
process opens the same database, so SQLite serializes their grants: two processes never hold the
lease together. The process sets the ordinary lease variables for itself, so the rest of the package
sees one coordinated install. The replica id is the role plus a random suffix (equal holders would
share one token), and the tokens are random. Only a role that may cut or move a fence enables the
operator routes.

**A Cloud cell** (`embed`). A cell runs one container on a volume that its Jobs also mount, so a
sidecar coordinator has no place and a shared one would join tenants' fences. The vault id is the
cell id. A new process waits out its predecessor's lease, at most one TTL, and never forces a release.

**A local install** (`embed_local`). Only `init` of a new vault on Linux and an owner's `store-mode release` create
the database, and they draw a random vault id. The database records that id with the vault's folder (`OwnVault`)
before a store has a fence in it, and every later process reads it back from there, so no setting has to carry it
and no two vaults share one. An install whose environment names a coordinator embeds nothing. Several processes of
one person write such a vault: the service, a stdio server for each open chat, a command. They ask each other for
the lease (`LeasePeers`).
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import secrets
import shlex
import sqlite3
import sys
import threading
import time
from collections.abc import Iterator, Mapping, MutableMapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import cloud_cell, state_paths, writer_lease
from .cli_ops import OpError

if TYPE_CHECKING:
    # The coordinator brings a web server, which a command that starts none must not pay for.
    from .lease_coordinator import EmbeddedCoordinator

log = logging.getLogger(__name__)

#: The coordinator database's file name in the vault's state directory. `reserved_paths` registers it
#: as a non-rebuildable family, so the cell backup carries it with the store whose fence it holds.
DATABASE_NAME = "writer-leases.sqlite"

#: The variables that `embed_over` sets for its process.
LEASE_SETTINGS = (
    "EVERMATTER_WRITER_LEASE_URL", "EVERMATTER_WRITER_LEASE_TOPOLOGY", "EVERMATTER_WRITER_LEASE_VAULT_ID",
    "EVERMATTER_WRITER_LEASE_REPLICA_ID", "EVERMATTER_WRITER_LEASE_TOKEN", "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN",
)

#: The lease TTL of a local process that has no setting for it. A killed process keeps the lease for one TTL,
#: and the next request of another process waits for it, so this is shorter than a configured install's.
LOCAL_TTL_SECONDS = 10.0

#: The shared-state namespace of the coordinator database that these processes use beside the lease itself.
_NAMESPACE = "writer-lease"

#: The refusals of a local install that cannot use the lease its vault was created with.
OTHER_AUTHORITY = "VAULT_STORE_OTHER_COORDINATOR"
OTHER_VAULT = "VAULT_STORE_OTHER_VAULT_SERVED"
LEFTOVER_STORE = "VAULT_STORE_LEFT_BY_EARLIER_VAULT"

_EMBEDDED: EmbeddedCoordinator | None = None


def database_path(vault_root: Path) -> Path:
    return state_paths.vault_state_dir(vault_root) / DATABASE_NAME


def fenced_vaults(database: Path) -> list[str]:
    """The vault ids that have a store fence in ``database``: none for a database that does not exist."""
    if not database.exists():
        return []
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as reader:
        if not _has_table(reader, "lease_collection_store_fences"):
            return []  # an `init` that was killed while it made the database
        return [row[0] for row in reader.execute("SELECT vault_id FROM lease_collection_store_fences ORDER BY vault_id")]


def _has_table(reader: sqlite3.Connection, name: str) -> bool:
    return reader.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def fenced_vault(database: Path, *, configured: str | None = None, for_export: bool = False) -> str | None:
    """Return the vault id that the vault's own lease database answers for, or None for a database with none.

    The database says which vault it was made for. It can hold the fences of other vaults too, because its owner
    may run one coordinator over it for all of them, so ``configured``, the id in the lease settings, decides where
    the database does not say. An offline Cloud export can use its own id on its private copy. A live local vault
    must never accept another authority merely because the existing fence could not be read.
    """
    try:
        rows = fenced_vaults(database)
        own = None if for_export else own_vault(database)
    except sqlite3.Error as error:
        if for_export and isinstance(error, sqlite3.OperationalError):
            return None
        raise _refusal(OTHER_AUTHORITY, f"Could not read the vault's lease database at {database}. Move that file out of the way, then run "
                       "`evermatter store-mode release --dry-run`: it names the command that makes a new one.") from error
    if own is not None:
        return own.vault_id
    if len(rows) < 2:
        return rows[0] if rows else None
    if for_export:
        return None
    if configured in rows:
        return configured
    raise _refusal(
        OTHER_AUTHORITY,
        f"The lease database at {database} serves several vaults and "
        + (f"none of them is {configured}, the EVERMATTER_WRITER_LEASE_VAULT_ID of this process. " if configured
           else "does not say which one this is. ")
        + f"Set EVERMATTER_WRITER_LEASE_VAULT_ID to this vault's own id, one of {', '.join(rows)}.")


def embed(role: str, vault_root: Path, *, operator: bool = False,
          env: MutableMapping[str, str] | None = None) -> EmbeddedCoordinator | None:
    """Start this process's coordinator and point its lease variables at it, once per process.

    Returns None outside a Cloud cell, and where the environment already names a coordinator.
    ``operator`` gives the process the operator credential that cuts or moves a store fence.
    """
    global _EMBEDDED
    values = os.environ if env is None else env
    if _EMBEDDED is not None:
        return _EMBEDDED
    if not cloud_cell.cloud_mode_enabled(values) or values.get("EVERMATTER_WRITER_LEASE_URL", "").strip():
        return None
    coordinator = embed_over(database_path(vault_root), role=role, vault_id=cloud_cell.configured_cell_id(values),
                             operator=operator, env=values)
    _EMBEDDED = coordinator
    wait_for_predecessor(writer_lease.LeaseConfig.from_env(values))
    return coordinator


def child_environment(env: Mapping[str, str]) -> dict[str, str]:
    """A copy of ``env`` for a child process that this process starts, such as the media or video-frames child.

    Only a process that embedded its coordinator here hands its child no lease variable: with the parent's own
    replica id the child would share the parent's token, so both would hold. Every other process's child inherits
    the lease settings, so on a coordinated install a child that started before a failover stays fenced.
    """
    if _EMBEDDED is None:
        return dict(env)
    return writer_lease.without_lease_authority(env)


def holds_store(vault_root: Path) -> bool:
    """Whether this vault keeps its pages or any collection in its store.

    A move puts the Records and Planning collections in the store before the pages, and a rollback returns the
    pages alone. So a file-mode cell can hold collections whose only current rows are in its store.
    """
    from .collection_store import export_member
    from .vault_store import mode

    return mode.store_mode_active(vault_root) or export_member.routes_live_store(vault_root)


def embed_for_store(role: str, vault_root: Path, *, operator: bool = False) -> EmbeddedCoordinator | None:
    """``embed`` for a process that opens the vault's store: a cell without a store keeps its unleased path."""
    if not cloud_cell.cloud_mode_enabled() or not holds_store(vault_root):
        return None
    return embed(role, vault_root, operator=operator)


def withdraw() -> None:
    """Stop this process's coordinator and drop its lease settings: the process then saves without a lease."""
    global _EMBEDDED
    coordinator, _EMBEDDED = _EMBEDDED, None
    if coordinator is None:
        return
    for name in LEASE_SETTINGS:
        os.environ.pop(name, None)
    coordinator.close()


def embed_over(database: Path, *, role: str, vault_id: str, operator: bool,
               env: MutableMapping[str, str]) -> EmbeddedCoordinator:
    """Serve a coordinator over ``database`` and set ``env``'s lease variables for one process of ``role``.

    The caller closes the coordinator. Outside a cell, the operator's export preparer uses it over a
    private copy of a restored coordinator database.
    """
    from .lease_coordinator import start_embedded

    database.parent.mkdir(parents=True, exist_ok=True)
    writer_token = secrets.token_urlsafe(32)
    operator_token = secrets.token_urlsafe(32) if operator else None
    coordinator = start_embedded(database, bearer_token=writer_token, operator_token=operator_token)
    env.update({
        "EVERMATTER_WRITER_LEASE_URL": coordinator.url,
        "EVERMATTER_WRITER_LEASE_TOPOLOGY": writer_lease.SINGLE_HOST,
        "EVERMATTER_WRITER_LEASE_VAULT_ID": vault_id,
        "EVERMATTER_WRITER_LEASE_REPLICA_ID": f"{role}-{secrets.token_hex(8)}",
        "EVERMATTER_WRITER_LEASE_TOKEN": writer_token,
    })
    if operator_token is not None:
        env["EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"] = operator_token
    else:
        env.pop("EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN", None)
    return coordinator


def wait_for_predecessor(config: writer_lease.LeaseConfig) -> None:
    """Wait until no other process holds the lease, for at most one TTL.

    A killed predecessor's lease lapses within one TTL, so a restart then writes at once instead of
    refusing its first write. A live holder renews, so after one TTL the wait ends and the first
    acquire refuses with ``WRITER_LEASE_REQUIRED``: the wait never releases another holder's lease.
    """
    client = writer_lease.LeaseCoordinatorClient(config)
    deadline = time.monotonic() + config.ttl_seconds
    while True:
        record = client.status()
        now = time.time()
        if record.holder is None or record.expires_at is None or record.expires_at <= now:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            log.warning("embedded lease: another process still holds the writer lease after one TTL")
            return
        time.sleep(min(remaining, max(0.05, record.expires_at - now)))


# --- a local install ---------------------------------------------------------------------

#: The shared-state key under which a lease database records the one local vault that it was made for.
_OWN_VAULT = "own-vault"


@dataclass(frozen=True)
class OwnVault:
    """The local vault that a lease database was made for: its id, and the folder that it was last opened in."""

    vault_id: str
    folder: Path


def own_vault(database: Path) -> OwnVault | None:
    """The vault that ``database`` was made for, or None: a Cloud cell's database does not say, nor does a shared one."""
    if not database.exists():
        return None
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as reader:
        if not _has_table(reader, "shared_state"):
            return None
        row = reader.execute("SELECT value FROM shared_state WHERE namespace = ? AND collection = '' AND key = ?",
                             (_NAMESPACE, _OWN_VAULT)).fetchone()
    if row is None:
        return None
    value = json.loads(row[0])
    return OwnVault(value["vault_id"], Path(value["folder"]))


def _record_own_vault(database: Path, vault: OwnVault) -> None:
    from .lease_coordinator import SQLiteStateStore

    SQLiteStateStore(database).put(
        _NAMESPACE, None, _OWN_VAULT, {"vault_id": vault.vault_id, "folder": str(vault.folder)}, None)


@dataclass(frozen=True)
class _Local:
    """What this process embedded for the one local vault that it serves."""

    database: Path
    coordinator: EmbeddedCoordinator
    vault_id: str
    replica_id: str
    #: The vault that the settings named before this one was opened; it is named again once this one is closed.
    configured_vault: str | None


_LOCAL: _Local | None = None
_LOCAL_LOCK = threading.Lock()

#: The process id that set the lease variables for itself. A child process inherits them with the environment and
#: would use its parent's lease, so `embed_local` drops them where this id is not its own process's.
_EMBEDDED_BY = "EVERMATTER_WRITER_LEASE_EMBEDDED_BY"


def local_install() -> bool:
    """Whether a vault of this process has, or may have, its own coordinator: nothing else grants its lease here."""
    if _LOCAL is not None:
        return True
    if not _may_embed_local():
        return False
    drop_inherited()
    return not _names_a_coordinator()


def _may_embed_local() -> bool:
    from . import read_door
    from .collection_store import capability

    return not (cloud_cell.cloud_mode_enabled() or read_door.in_door()
                or capability.vault_store_migration_platform_refusal() is not None)


def drop_inherited() -> None:
    if (owner := os.environ.get(_EMBEDDED_BY)) is not None and owner != str(os.getpid()):
        _forget_lease_authority()


def _names_a_coordinator() -> bool:
    return any(os.environ.get(name, "").strip()
               for name in ("EVERMATTER_WRITER_LEASE_URL", "EVERMATTER_WRITER_LEASE_TOPOLOGY"))


def embed_local(vault_root: Path, *, operator: bool = False, create: bool = False) -> bool:
    """Give this process of a local install the coordinator that its vault was created with.

    Returns whether the process has it. It has none in a Cloud cell, in a read door, on a platform that no
    new vault enters store mode on, where the environment names a coordinator, and where the vault has no
    such database: a vault on files, or one whose own coordinator this process was not told about. Those
    keep exactly the answers they had. ``create`` is for ``init`` and for the owner's release of a store claim,
    which make the database. An implicit creation would give a store that another coordinator guards a second
    authority.
    """
    global _EMBEDDED, _LOCAL
    if not _may_embed_local():
        return False
    database = database_path(vault_root)
    with _LOCAL_LOCK:
        if _LOCAL is not None:
            if _LOCAL.database != database:
                raise _refusal(
                    OTHER_VAULT, "this process already serves another vault. Restart Evermatter to open this one.")
            if (os.environ.get("EVERMATTER_WRITER_LEASE_URL") != _LOCAL.coordinator.url
                    or os.environ.get("EVERMATTER_WRITER_LEASE_VAULT_ID") != _LOCAL.vault_id
                    or os.environ.get("EVERMATTER_WRITER_LEASE_REPLICA_ID") != _LOCAL.replica_id):
                raise _refusal(OTHER_AUTHORITY, "The lease settings changed while the vault was open. Restart Evermatter.")
            return True
        drop_inherited()
        if _names_a_coordinator():
            _require_same_authority(database)
            return False
        vault_id = fenced_vault(database, configured=os.environ.get("EVERMATTER_WRITER_LEASE_VAULT_ID"))
        if vault_id is None:
            if not create:
                return False
            vault_id = f"local-{secrets.token_hex(16)}"
        own = OwnVault(vault_id, state_paths.resolved_vault_path(vault_root))
        if own_vault(database) != own:
            # Before the store gets its fence, so an `init` that a kill ends here is finished under the same id.
            _record_own_vault(database, own)
        # A preference or an idle release would move the lease for no process that asked (`LeasePeers`).
        for name in ("EVERMATTER_WRITER_LEASE_PREFERRED", "EVERMATTER_WRITER_LEASE_IDLE_SECONDS"):
            os.environ.pop(name, None)
        if not os.environ.get("EVERMATTER_WRITER_LEASE_TTL", "").strip():
            os.environ["EVERMATTER_WRITER_LEASE_TTL"] = f"{LOCAL_TTL_SECONDS:g}"
        coordinator = embed_over(database, role="local", vault_id=vault_id, operator=operator, env=os.environ)
        os.environ[_EMBEDDED_BY] = str(os.getpid())
        # At exit it runs after the lease manager's close, and it answers what a store thread still asks before its
        # database closes. A command may end while that thread starts.
        atexit.register(coordinator.close)
        _EMBEDDED = coordinator
        configured = os.environ.get("EVERMATTER_VAULT_PATH")
        _LOCAL = _Local(database, coordinator, vault_id, os.environ["EVERMATTER_WRITER_LEASE_REPLICA_ID"], configured)
        if configured is None or Path(configured).expanduser().resolve() != Path(vault_root).resolve():
            # `--vault` named another vault than the settings. The lease code asks for the configured one, and its folder
            # layout would then count for this one too.
            os.environ["EVERMATTER_VAULT_PATH"] = str(Path(vault_root).resolve())
        return True


def _end_local() -> None:
    """Undo `embed_local`: this process has no coordinator and no lease settings of its own afterwards."""
    global _EMBEDDED, _LOCAL
    with _LOCAL_LOCK:
        if _LOCAL is None:
            return
        coordinator, configured, _EMBEDDED, _LOCAL = _LOCAL.coordinator, _LOCAL.configured_vault, None, None
        if configured is None:
            os.environ.pop("EVERMATTER_VAULT_PATH", None)
        else:
            os.environ["EVERMATTER_VAULT_PATH"] = configured
        _forget_lease_authority()
        atexit.unregister(coordinator.close)
        coordinator.close()


def reset_local_for_tests() -> None:
    """End a test's own coordinator. Outside the tests a process keeps it until it exits."""
    if _LOCAL is not None:
        writer_lease.reset_managers_for_tests()
        _end_local()


def _forget_lease_authority() -> None:
    kept = writer_lease.without_lease_authority(os.environ)
    for name in os.environ.keys() - kept.keys():
        del os.environ[name]


def require_free_for_new_vault(vault_root: Path) -> None:
    """Refuse a new vault that this process or its path cannot give a store of its own, before ``init`` writes a file.

    The store keeps the pages of a vault whose folder a person removed. A new vault at that path would take over
    a store that does not match it. An `init` that a kill ended before it made a store leaves only its lease
    database, which the next one goes on with. An install with a configured coordinator keeps the answers it had.
    """
    from .collection_store import connection

    database = database_path(vault_root)
    if _LOCAL is None and os.environ.get("EVERMATTER_WRITER_LEASE_URL", "").strip():
        return
    if _LOCAL is not None and _LOCAL.database != database:
        raise OpError(
            OTHER_VAULT, "This Evermatter process already has another vault open, so it cannot create one.",
            "Restart Evermatter, then create the new vault.")
    left = connection.store_path(vault_root).exists()
    if fenced_vault(database) is None:
        if not left:
            return
        # A configured coordinator guards that store. A database made here would be a second one over it.
        raise OpError(
            LEFTOVER_STORE, "An earlier vault in this folder left its saved records in Evermatter's store, and this "
            "terminal does not have that vault's lease settings.",
            "To open that vault again, bring its folder back and use its lease settings. Otherwise choose another "
            f"folder for the new vault, or first stop its service and move {database.parent} away, which holds those records.")
    if left or fenced_vaults(database):
        raise OpError(
            LEFTOVER_STORE, "An earlier vault in this folder left its saved pages in Evermatter's store.",
            "If you moved or renamed that vault's folder, open it in its new place first with "
            "`EVERMATTER_VAULT_PATH=NEW_FOLDER evermatter read_memory index.md`, and then create this one. Otherwise "
            f"choose another folder for the new vault, or first move {database.parent} away, which holds those pages.")


def brings_own_settings(vault_root: Path) -> bool:
    """Whether this process saves ``vault_root`` under the vault's own coordinator, whatever vault its environment names."""
    database = database_path(vault_root)
    if _LOCAL is not None:
        return _LOCAL.database == database
    return not _names_a_coordinator() and _may_embed_local() and own_vault(database) is not None


def unfinished_move(vault_root: Path) -> str | None:
    """How to finish an ``init`` that ended after it made the vault's coordinator and before its store was used.

    A vault that went back to files reads the same, and the same command moves it again.
    """
    from .collection_store import custody
    from .vault_store import mode

    if own_vault(database_path(vault_root)) is None or mode.store_mode_active(vault_root):
        return None
    if not custody.verify(vault_root, entering=True).verified:
        return ("Its pages are in files, and they stay there. Only a vault outside every synced folder, with its saved "
                "state on a local drive, moves into the store.")
    return ("Its pages are in files, not in the store. To move them there, run `evermatter store-mode migrate --apply "
            f"--why 'finish the setup' --vault {shlex.quote(str(vault_root))}`.")


@contextmanager
def new_vault_lease(vault_root: Path) -> Iterator[str | None]:
    """Give ``init`` the coordinator that it creates for a new vault, for as long as it moves the vault to the store.

    Yields None, or why the coordinator did not start, as the end of a sentence. The process has none afterwards,
    so one that goes on, such as the terminal UI, may create another vault or serve this one like any other process.
    """
    from .collection_store.connection import CollectionStoreError

    before, failed = _LOCAL, None
    try:
        # Elsewhere a new vault without a configured coordinator stays on files until that platform is accepted.
        if sys.platform == "linux":
            embed_local(vault_root, operator=True, create=True)
    except CollectionStoreError:
        raise
    except (OSError, RuntimeError, sqlite3.Error) as error:
        log.warning("the new vault's lease coordinator did not start", exc_info=True)
        failed = f"its lease coordinator did not start ({type(error).__name__}: {error})"
    try:
        yield failed
    finally:
        if before is None:
            _end_local()


def _refusal(code: str, reason: str) -> Exception:
    from .collection_store.connection import CollectionStoreError

    return CollectionStoreError(code, reason)


def require_one_authority(vault_root: Path, vault_id: str) -> None:
    """Refuse, when a service is about to serve the store, a lease database that the vault got since the service started.

    The service proved its configured coordinator at its start (`_require_same_authority`). An owner's `store-mode
    release` may have made the vault's own database since, always with a new id. A comparison is enough for that, and
    a request could fail here, which would leave the store unserved until a restart. A process that serves the
    database itself, such as a Cloud cell, has nothing to compare.
    """
    if _EMBEDDED is not None or not _names_a_coordinator():
        return
    own = fenced_vault(database_path(vault_root), configured=vault_id)
    if own is not None and own != vault_id:
        raise _refusal(OTHER_AUTHORITY, "This vault got its own lease database while the service started. Stop the "
                       "service, unset EVERMATTER_WRITER_LEASE_URL and start it again.")


def _require_same_authority(database: Path) -> None:
    """Refuse a configured coordinator that does not serve the database this vault was created with.

    Two coordinators would each grant the lease of one store, so two processes would write it at once. The
    configured one proves that it opens the same database by answering a random value that this process wrote
    there. A coordinator that cannot answer now may grant a lease later, so the owner must retry the check.
    """
    vault_id = fenced_vault(database, configured=os.environ.get("EVERMATTER_WRITER_LEASE_VAULT_ID", "").strip())
    if vault_id is None:
        return
    from .lease_coordinator import SQLiteStateStore

    refused = _refusal(
        OTHER_AUTHORITY,
        "Evermatter could not verify that the configured coordinator uses this vault's lease database. "
        f"Start the coordinator with EVERMATTER_LEASE_COORDINATOR_DB={database} and set "
        f"EVERMATTER_WRITER_LEASE_VAULT_ID={vault_id}, or unset EVERMATTER_WRITER_LEASE_URL.")
    try:
        config = writer_lease.LeaseConfig.from_env()
    except ValueError as error:
        raise refused from error
    if config.vault_id != vault_id:
        raise refused
    key, nonce = f"authority.{secrets.token_hex(8)}", secrets.token_hex(16)
    try:
        state = SQLiteStateStore(database)
        state.put(_NAMESPACE, None, key, {"nonce": nonce}, 60.0)
        try:
            found = writer_lease.LeaseCoordinatorClient(config).shared_state(_NAMESPACE, key)
        finally:
            state.delete(_NAMESPACE, None, key)
    except (OpError, sqlite3.Error) as error:
        raise refused from error
    if found != {"nonce": nonce}:
        raise refused


#: How long a request for the lease stands unless its process repeats it, so a killed one stops asking.
_ASK_TTL_SECONDS = 3.0


class LeasePeers:
    """How the local processes that write one vault ask each other for its lease.

    One process holds the lease for as long as it runs, so without this a second open chat could not save at
    all. A process whose request finds the lease held writes a short-lived row in the coordinator database that
    both open. The holder sees it, finishes its work, flushes its store and releases the lease through the same
    steps as an idle release. The rows only ask: the coordinator's grant stays the one authority, and a holder
    that never answers keeps the lease. They sort by time, so the process that asked first takes it first.
    """

    def __init__(self, database: Path, replica_id: str) -> None:
        from .lease_coordinator import SQLiteStateStore

        self._state = SQLiteStateStore(database)
        self._replica_id = replica_id

    def new_ask(self) -> str:
        return f"ask.{time.time_ns():020d}.{self._replica_id}.{secrets.token_hex(4)}"

    def ask(self, key: str) -> None:
        """Ask for the lease under ``key``, or keep asking."""
        self._state.put(_NAMESPACE, None, key, {}, _ASK_TTL_SECONDS)

    def withdraw(self, key: str) -> None:
        self._state.delete(_NAMESPACE, None, key)

    def _others(self) -> list[str]:
        return [key for key in self._state.live_keys(_NAMESPACE, None)
                if key.startswith("ask.") and key.split(".")[2] != self._replica_id]

    def asked(self) -> bool:
        """Whether another process asks for the lease now."""
        return bool(self._others())

    def is_next(self, key: str) -> bool:
        """Whether no other process asked before ``key`` did."""
        return all(key < other for other in self._others())


def peers_of(config: writer_lease.LeaseConfig) -> LeasePeers | None:
    """The other local processes that a manager of ``config`` shares its lease with, or None.

    None for a configured coordinator and in a Cloud cell, whose holders keep the lease as before, and for an
    owner's offline step, which holds its own lease until it ends.
    """
    local = _LOCAL
    if local is None or config.url != local.coordinator.url or config.replica_id != local.replica_id:
        return None
    return LeasePeers(local.database, local.replica_id)


def sole_store(vault_root: Path) -> bool:
    """Whether the store on this computer is the only original of what it holds for the vault, because the vault
    brought its own coordinator. What the store writes into the vault's folder is then its output.

    This is also true after a rollback to files: the store goes on holding the vault's Records.
    """
    return _LOCAL is not None and _LOCAL.database == database_path(vault_root)


def shares_lease() -> bool:
    """Whether this process shares its vault's lease with other local processes."""
    return _LOCAL is not None
