"""The namespace each cell's row stores (Substrate migration 0123): what cellctl writes, when, and who reads it."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import UTC, datetime

import asyncpg
import pytest
from keycustodian.cells import namespace_names

from cellctl import db, reconcile
from cellctl.state import IDENTITY_CONFLICT, ClusterObservation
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


async def _pass(connection, cluster: FakeClusterGateway, *, new_cell_namespaces: bool = False) -> None:
    config = dataclasses.replace(
        _cluster_config(), new_cell_namespaces=new_cell_namespaces, namespace_column=True)
    await reconcile.reconcile_once(
        connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), config, now=NOW)


def _applied_namespaces(cluster: FakeClusterGateway) -> set[str]:
    """Every namespace the cluster was asked to create or to hold an object in."""
    return {name for _, kind, name in cluster.applied if kind == "Namespace"} | {ns for ns, _, _ in cluster.applied if ns}


async def _row(connection):
    return (await db.select_all_rows(connection, namespace=True))[0]


async def test_a_new_cell_takes_the_legacy_name_while_the_setting_is_off(cell_db: CellDatabase) -> None:
    await _seed_cell(cell_db, CELL, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = NamespaceCluster()
    try:
        await _pass(connection, cluster)
        assert (await _row(connection)).namespace == LEGACY
        assert _applied_namespaces(cluster) == {LEGACY}
    finally:
        await connection.close()


async def test_a_new_cell_takes_the_new_name_when_the_setting_is_on(cell_db: CellDatabase) -> None:
    await _seed_cell(cell_db, CELL, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = NamespaceCluster()
    try:
        await _pass(connection, cluster, new_cell_namespaces=True)
        assert (await _row(connection)).namespace == NEW
        assert _applied_namespaces(cluster) == {NEW}
        # The next pass reads the stored name back and finds its own namespace, not a twin to refuse.
        cluster.observations[CELL] = _served(CELL)
        await _pass(connection, cluster, new_cell_namespaces=True)
        row = await _row(connection)
        assert (row.namespace, row.last_error_code) == (NEW, None)
    finally:
        await connection.close()


@pytest.mark.parametrize("live", [LEGACY, NEW])
async def test_a_live_cell_keeps_the_namespace_the_cluster_holds_whatever_the_setting(
    cell_db: CellDatabase, live: str,
) -> None:
    """Catches a cell re-homed by the setting: a pre-0123 row stores nothing, and its live namespace must be recorded."""
    await _seed_cell(cell_db, CELL, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = NamespaceCluster(existing=(live,))
    cluster.observations[CELL] = _served(CELL)
    try:
        await _pass(connection, cluster, new_cell_namespaces=True)
        row = await _row(connection)
        assert (row.namespace, row.last_error_code) == (live, None)
        assert _applied_namespaces(cluster) <= {live}
    finally:
        await connection.close()


async def test_the_namespace_is_stored_before_the_first_apply(cell_db: CellDatabase, monkeypatch) -> None:
    """Catches a crash between the apply and the write, which would leave a namespace the gateway cannot find."""
    await _seed_cell(cell_db, CELL, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = NamespaceCluster()
    write_observed = db.write_observed

    async def recording(connection, cell_id, updates):
        if "namespace" in updates:
            cluster.events.append(("write_namespace", updates["namespace"]))
        return await write_observed(connection, cell_id, updates)

    monkeypatch.setattr(db, "write_observed", recording)
    try:
        await _pass(connection, cluster, new_cell_namespaces=True)
    finally:
        await connection.close()
    assert cluster.events[0] == ("write_namespace", NEW)
    assert ("apply_statefulset", NEW, 1) in cluster.events


async def test_a_refused_namespace_write_stops_the_cell_as_an_identity_conflict(
    cell_db: CellDatabase, monkeypatch,
) -> None:
    """Catches a retry under another name: a snapshot older than the stored name must neither apply nor overwrite."""
    await _seed_cell(cell_db, CELL, "tenant-a")
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute("UPDATE exomem_cloud_cells SET namespace = $1 WHERE cell_id = $2", LEGACY, CELL)
    finally:
        await owner.close()
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = NamespaceCluster()
    select_all_rows = db.select_all_rows

    async def stale(connection, **kwargs):
        return [dataclasses.replace(row, namespace=None) for row in await select_all_rows(connection, **kwargs)]

    monkeypatch.setattr(db, "select_all_rows", stale)
    try:
        await _pass(connection, cluster, new_cell_namespaces=True)
        monkeypatch.setattr(db, "select_all_rows", select_all_rows)
        row = await _row(connection)
    finally:
        await connection.close()
    assert (row.namespace, row.observed_state, row.last_error_code) == (LEGACY, "failed", IDENTITY_CONFLICT)
    assert cluster.applied == {}


async def test_every_lookup_reads_the_stored_name(cell_db: CellDatabase) -> None:
    """Catches a site that still derives exo-cell-<id>: deleting a cell stored under the new name must reach that one."""
    await _seed_cell(cell_db, CELL, "tenant-a", desired_state="deleted")
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute("UPDATE exomem_cloud_cells SET namespace = $1 WHERE cell_id = $2", NEW, CELL)
    finally:
        await owner.close()
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = NamespaceCluster(existing=(NEW,))
    cluster.observations[CELL] = _served(CELL)
    try:
        await _pass(connection, cluster)
    finally:
        await connection.close()
    assert cluster.deleted_namespaces == {NEW}


async def _drop_namespace_column(cell_db: CellDatabase) -> None:
    """The control database as it is before Substrate applies migration 0123."""
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute("DROP TRIGGER exomem_cloud_cells_namespace_final_trigger ON exomem_cloud_cells; "
                            "ALTER TABLE exomem_cloud_cells DROP COLUMN namespace")
    finally:
        await owner.close()


async def test_a_schema_without_the_column_runs_on_legacy_names_and_writes_no_namespace(
    cell_db: CellDatabase, monkeypatch,
) -> None:
    """Catches a cellctl that stops, or writes a column that is not there, before Substrate's manual deploy."""
    await _drop_namespace_column(cell_db)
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
        config = await reconcile._observe_namespace_column(connection, _cluster_config())
        assert config.namespace_column is False
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), config, now=NOW)
    finally:
        await connection.close()
    assert _applied_namespaces(cluster) == {LEGACY}
    assert written and not any("namespace" in updates for updates in written)


async def test_cellctl_stops_at_startup_when_new_cells_are_to_take_new_names_and_the_column_is_absent(
    cell_db: CellDatabase, tmp_path,
) -> None:
    """Catches evm-cell- names minted with nowhere to record them: the one case that refuses the missing column."""
    await _drop_namespace_column(cell_db)
    config = dataclasses.replace(_cluster_config(), new_cell_namespaces=True)

    with pytest.raises(reconcile.NamespaceColumnMissing, match="migration 0123_exomem_cloud_cell_namespace"):
        await asyncio.wait_for(reconcile.run_loop(
            cell_db.dsn(role="exomem_cellctl"), NamespaceCluster(), FakeHetznerVolumeProvider(),
            _secrets_config(), config, heartbeat_path=str(tmp_path / "heartbeat")), timeout=20)


async def test_the_column_counts_as_present_only_where_cellctl_may_read_and_update_it(cell_db: CellDatabase) -> None:
    """Catches a column that Substrate added before its grants: a pass would fail on every namespace write."""
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    try:
        assert await db.has_namespace_column(connection) is True
        owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
        try:
            await owner.execute("REVOKE UPDATE (namespace) ON exomem_cloud_cells FROM exomem_cellctl")
        finally:
            await owner.close()
        assert await db.has_namespace_column(connection) is False
    finally:
        await connection.close()
