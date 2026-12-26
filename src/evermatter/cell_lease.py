"""The writer lease of a Cloud cell process that writes the vault store.

A cell runs one container on a volume that its Jobs also mount, so a sidecar coordinator has no
place and a shared one would join tenants' fences. Each process that writes the store therefore
serves the shipped coordinator app on its own loopback port (`lease_coordinator.start_embedded`),
over one database in the vault's state directory on the cell volume. Every such process opens the
same database, so SQLite serializes their grants: two processes never hold the lease together.

The process sets the ordinary lease variables for itself: the vault id is the cell id, the replica
id is the role plus a random suffix (equal holders would share one token), and the tokens are
random. Only a role that may cut or move a fence (`init`, `import`) enables the operator routes.
A new process waits out its predecessor's lease, at most one TTL, and never forces a release.
"""

from __future__ import annotations

import logging
import os
import secrets
import time
from collections.abc import Mapping, MutableMapping
from pathlib import Path

from . import cloud_cell, state_paths, writer_lease
from .lease_coordinator import EmbeddedCoordinator, start_embedded

log = logging.getLogger(__name__)

#: The coordinator database's file name in the vault's state directory. `reserved_paths` registers it
#: as a non-rebuildable family, so the cell backup carries it with the store whose fence it holds.
DATABASE_NAME = "writer-leases.sqlite"

#: The variables that `embed_over` sets for its process.
LEASE_SETTINGS = (
    "EVERMATTER_WRITER_LEASE_URL", "EVERMATTER_WRITER_LEASE_TOPOLOGY", "EVERMATTER_WRITER_LEASE_VAULT_ID",
    "EVERMATTER_WRITER_LEASE_REPLICA_ID", "EVERMATTER_WRITER_LEASE_TOKEN", "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN",
)

_EMBEDDED: EmbeddedCoordinator | None = None


def database_path(vault_root: Path) -> Path:
    return state_paths.vault_state_dir(vault_root) / DATABASE_NAME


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
            log.warning("cell lease: another process still holds the writer lease after one TTL")
            return
        time.sleep(min(remaining, max(0.05, record.expires_at - now)))
