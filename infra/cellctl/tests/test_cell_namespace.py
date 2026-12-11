"""The namespace each cell's row stores (Substrate migration 0123): cellctl reads it and never writes it."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import asyncpg
from keycustodian.cells import namespace_names

from cellctl import db, reconcile
from cellctl.state import ClusterObservation
from cellctl.storage.fake_hetzner import FakeHetznerVolumeProvider

from .conftest import CellDatabase
from .test_reconcile import (
    FakeClusterGateway,
    _cluster_config,
    _secrets_config,
    _seed_cell,
    _served,
)

CELL = "aaaaaaaaaaaaaaaa"
LEGACY, NEW = namespace_names(CELL)
NOW = datetime(2026, 1, 1, tzinfo=UTC)


class NamespaceCluster(FakeClusterGateway):
    """A cluster that answers by the name it is asked, as the real client does: a namespace exists under one name."""

    def __init__(self, existing: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.existing = set(existing)

    def observe(self, cell_id: str, namespace: str) -> ClusterObservation:
        other = next(name for name in namespace_names(cell_id) if name != namespace)
        here = namespace in self.existing
        return dataclasses.replace(
            super().observe(cell_id, namespace), namespace_exists=here,
            namespace_cell_label=cell_id if here else None, namespace_twin_exists=other in self.existing)

    def apply_all(self, manifests: list[dict]) -> None:
        super().apply_all(manifests)
        self.existing |= {m["metadata"]["name"] for m in manifests if m["kind"] == "Namespace"}


async def _pass(connection, cluster: FakeClusterGateway, *, namespace_column: bool = True) -> None:
    config = dataclasses.replace(_cluster_config(), namespace_column=namespace_column)
    await reconcile.reconcile_once(
        connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), config, now=NOW)


def _applied_namespaces(cluster: FakeClusterGateway) -> set[str]:
    """Every namespace the cluster was asked to create or to hold an object in."""
    return {name for _, kind, name in cluster.applied if kind == "Namespace"} | {ns for ns, _, _ in cluster.applied if ns}


async def _store_namespace(cell_db: CellDatabase, name: str) -> None:
    """What Substrate holds for a cell whose row stores a name: cellctl never writes the column."""
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute("UPDATE exomem_cloud_cells SET namespace = $1 WHERE cell_id = $2", name, CELL)
    finally:
        await owner.close()


async def test_a_row_that_stores_no_namespace_is_addressed_as_exo_cell_and_stays_empty(cell_db: CellDatabase) -> None:
    """Catches a cellctl that writes the column: Substrate's write-once trigger would then bind it to a name for good."""
    await _seed_cell(cell_db, CELL, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = NamespaceCluster()
    try:
        await _pass(connection, cluster)
        row = (await db.select_all_rows(connection, namespace=True))[0]
    finally:
        await connection.close()
    assert _applied_namespaces(cluster) == {LEGACY}
    assert row.namespace is None


async def test_a_row_that_stores_a_namespace_is_applied_under_that_name(cell_db: CellDatabase) -> None:
    """Catches a create site that derives exo-cell-<id> instead of reading the stored name."""
    await _seed_cell(cell_db, CELL, "tenant-a")
    await _store_namespace(cell_db, NEW)
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = NamespaceCluster()
    try:
        await _pass(connection, cluster)
    finally:
        await connection.close()
    assert _applied_namespaces(cluster) == {NEW}


async def test_every_lookup_reads_the_stored_name(cell_db: CellDatabase) -> None:
    """Catches a site that still derives exo-cell-<id>: deleting a cell stored under the new name must reach that one."""
    await _seed_cell(cell_db, CELL, "tenant-a", desired_state="deleted")
    await _store_namespace(cell_db, NEW)
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = NamespaceCluster(existing=(NEW,))
    cluster.observations[CELL] = _served(CELL)
    try:
        await _pass(connection, cluster)
    finally:
        await connection.close()
    assert cluster.deleted_namespaces == {NEW}


async def test_a_schema_without_the_column_runs_on_legacy_names_and_writes_no_namespace(
    cell_db: CellDatabase, monkeypatch,
) -> None:
    """Catches a cellctl that stops, or reads a column that is not there, on a database that predates 0123."""
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute("DROP TRIGGER exomem_cloud_cells_namespace_final_trigger ON exomem_cloud_cells; "
                            "ALTER TABLE exomem_cloud_cells DROP COLUMN namespace")
    finally:
        await owner.close()
    await _seed_cell(cell_db, CELL, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    written: list[dict] = []
    write_observed = db.write_observed

    async def recording(connection, cell_id, updates):
        written.append(updates)
        return await write_observed(connection, cell_id, updates)

    monkeypatch.setattr(db, "write_observed", recording)
    cluster = NamespaceCluster()
    try:
        assert await db.has_namespace_column(connection) is False
        await _pass(connection, cluster, namespace_column=False)
    finally:
        await connection.close()
    assert _applied_namespaces(cluster) == {LEGACY}
    assert written and not any("namespace" in updates for updates in written)


async def test_the_column_counts_as_present_for_a_role_that_may_only_read_it(cell_db: CellDatabase) -> None:
    """Catches a cellctl that ignores stored names where the UPDATE grant is missing, though it never writes the column."""
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    try:
        owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
        try:
            await owner.execute("REVOKE UPDATE (namespace) ON exomem_cloud_cells FROM exomem_cellctl")
        finally:
            await owner.close()
        assert await db.has_namespace_column(connection) is True
    finally:
        await connection.close()
