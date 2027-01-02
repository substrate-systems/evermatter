"""End-to-end tests for the reconcile.py orchestrator (3.3, 3.5, 3.7), wired
to a disposable Postgres and fakes standing in for Kubernetes and B2/Hetzner.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import json
import logging
import time
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import asyncpg
import pytest
import urllib3.exceptions

from cellctl import alerts, db, reconcile
from cellctl import decide as decide_module
from cellctl.capacity import CapacityObservation, LocalCapacityObservation, NodeObservation
from cellctl.decide import _identity_conflict
from cellctl.exports import ExportJob
from cellctl.imports import StagedObjects
from cellctl.manifests import (
    LIVENESS_TIMING,
    STORAGE_CLASS,
    ResourceSettings,
    memory_mib,
    namespace_name,
)
from cellctl.reconcile import _augment_deletion_observation
from cellctl.secrets import wrap_secret
from cellctl.state import CellRow, ClusterObservation, RolloutRow
from cellctl.storage.fake_b2 import FakeB2
from cellctl.storage.fake_hetzner import FakeHetznerVolumeProvider
from cellctl.storage.interface import VolumeInfo

from .conftest import CellDatabase, insert_tenant, tenant_uuid
from .fake_s3 import FakeS3

IMAGE_A = "registry.example/cell@sha256:" + "a" * 64


def _served(cell_id: str = "aaaaaaaaaaaaaaaa", **overrides: object) -> ClusterObservation:
    """A cell that already exists, is bound and Ready on IMAGE_A -- the
    "clean, converged" baseline most reconcile tests start their second
    pass from. Carries a matching namespace label and PV binding identity
    so it never trips the D4/M4 identity-conflict check by accident."""

    defaults: dict[str, object] = dict(
        namespace_exists=True,
        namespace_cell_label=cell_id,
        pvc_bound=True,
        pvc_uid="pvc-uid-1",
        pv_claim_ref_uid="pvc-uid-1",
        pv_storage_class=STORAGE_CLASS,
        statefulset_exists=True,
        statefulset_image=IMAGE_A,
        statefulset_replicas=1,
        pod_ready=True,
        ready_pod_image=IMAGE_A,
    )
    defaults.update(overrides)
    return ClusterObservation(**defaults)


def roomy_nodes(*names: str) -> dict[str, NodeObservation]:
    """Nodes whose CPU and memory never limit the places a test counts."""
    return {name: NodeObservation(name=name, cpu=Decimal(64), memory=Decimal(512 * 1024**3)) for name in names}


class FakeClusterGateway:
    def __init__(self) -> None:
        self.applied: dict[tuple, dict] = {}
        self.jobs: list[dict] = []
        self.deleted_namespaces: set[str] = set()
        self.observations: dict[str, ClusterObservation] = {}
        self.pv_claims: set[str] = set()  # namespaces a fake PV still claimRefs to
        self.admission_confined = True
        self.admission_missing: set[str] = set()
        self.admission_checks: list[tuple[str, str, str | None]] = []
        self.events: list[tuple] = []
        # The relayed grants' ConfigMap data; None until cellctl first writes it.
        self.cell_deletions: dict[str, str] | None = None
        # The creation time of each node-local datastore snapshot record, None for one that shows none; a listing
        # that is set to fail raises as the real client does on a failed page.
        self.node_snapshots: list[datetime | None] = []
        self.node_snapshot_listing_fails = False
        self.node_snapshot_listings = 0
        # automate-cloud-releases D4: each cell's readiness answer and traffic history.
        self.readiness: dict[str, bytes] = {}
        # automate-cloud-releases D10: each waiting target's not-ready answer, and the cells whose answer was read.
        self.target_readiness: dict[str, bytes] = {}
        self.target_reads: list[str] = []
        self.target_read_batches: list[list[str]] = []
        self.histories: dict[str, bytes] = {}
        self.history_reads: list[str] = []
        # Server-side apply's field ownership of each StatefulSet's annotations, by namespace:
        # the keys a patch (an Update entry) owns, which an apply that omits them keeps.
        self.patch_owned: dict[str, set[str]] = {}
        # The qualification record's backupRetentionFloor (None while unset); a read that is set to fail raises as
        # the real client does on an unreachable API.
        self.retention_floor: str | None = None
        self.retention_floor_read_fails = False
        self.retention_floor_reads = 0

    def backup_retention_floor(self) -> str | None:
        self.retention_floor_reads += 1
        if self.retention_floor_read_fails:
            raise TimeoutError("the API server did not answer")
        return self.retention_floor

    def observe(self, cell_id: str, namespace: str) -> ClusterObservation:
        observation = self.observations.get(cell_id, ClusterObservation())
        manifest = self.applied.get((namespace, "StatefulSet", "cell"))
        if manifest is not None:
            containers = manifest.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
            env = {entry.get("name"): entry.get("value") for entry in (containers[0].get("env") or [])} if containers else {}
            engines = env.get("EXOMEM_MEDIA_ENGINES")
            if engines != observation.statefulset_media_engines:
                observation = dataclasses.replace(observation, statefulset_media_engines=engines)
        return observation

    def observe_cells(self, cells: dict[str, str]) -> dict[str, ClusterObservation | Exception]:
        results: dict[str, ClusterObservation | Exception] = {}
        for cell_id, namespace in cells.items():
            try:
                results[cell_id] = self.observe(cell_id, namespace)
            except Exception as error:  # noqa: BLE001 - the per-cell error ClusterClient returns
                results[cell_id] = error
        return results

    def apply_all(self, manifests: list[dict]) -> None:
        for manifest in manifests:
            key = (manifest["metadata"].get("namespace", ""), manifest["kind"], manifest["metadata"]["name"])
            if manifest["kind"] == "StatefulSet":
                # An applied value that differs is forced away from the patch; an omitted key the patch owns stays.
                live = self.applied.get(key, {}).get("metadata", {}).get("annotations", {})
                applied = manifest["metadata"].get("annotations", {})
                owned = self.patch_owned.setdefault(key[0], set())
                owned -= {name for name in owned if name in applied and applied[name] != live.get(name)}
                kept = {name: live[name] for name in owned if name not in applied and name in live}
                if kept:
                    manifest = {**manifest, "metadata": {**manifest["metadata"], "annotations": {**applied, **kept}}}
            self.applied[key] = manifest
            if manifest["kind"] == "StatefulSet":
                self.events.append(("apply_statefulset", key[0], manifest["spec"]["replicas"]))

    def probe_image_admission(self, namespace: str, image: str) -> None:
        self.events.append(("probe_image_admission", namespace, image))

    def delete_namespace(self, name: str) -> None:
        self.deleted_namespaces.add(name)

    def delete_secret(self, namespace: str, name: str, *, cell_id: str) -> bool:
        observation = self.observations.get(cell_id, ClusterObservation())
        if namespace != namespace_name(cell_id) or (observation.namespace_exists
                and observation.namespace_cell_label != cell_id):
            return False
        self.applied.pop((namespace, "Secret", name), None)
        self.events.append(("delete_secret", namespace, name))
        return True

    def delete_cell_secrets(self, namespace: str, *, cell_id: str) -> bool:
        removed = self.delete_secret(namespace, "cell-credentials", cell_id=cell_id)
        if removed:
            self.events.append(("delete_cell_secrets", namespace))
        return removed

    def observe_catalogue_builds(self):
        return {}

    def delete_catalogue_build_job(self, namespace: str, name: str) -> None:
        self.events.append(("delete_catalogue_build_job", namespace, name))

    def delete_job(self, namespace: str, name: str) -> None:
        self.events.append(("delete_job", namespace, name))

    def delete_snapshot_backup(self, namespace: str, snapshot: str, claim: str) -> None:
        self.events.append(("delete_snapshot_backup", namespace, snapshot, claim))
        names = {snapshot, claim}
        self.jobs[:] = [m for m in self.jobs if m["metadata"]["name"] not in names]
        for kind, name in (("VolumeSnapshot", snapshot), ("PersistentVolumeClaim", claim)):
            self.applied.pop((namespace, kind, name), None)

    def observe_export_job(self, namespace: str, export_id: str, *, step: str) -> ExportJob:
        return ExportJob()

    def delete_export_staging(self, namespace: str, export_id: str) -> None:
        self.events.append(("delete_export_staging", namespace, export_id))

    def run_job(self, manifest: dict) -> None:
        self.jobs.append(manifest)

    def cell_volumes_absent(self, cell_id: str) -> bool:
        return all(name not in self.pv_claims for name in (f"exo-cell-{cell_id}", f"evm-cell-{cell_id}"))

    def admission_policy_present(
        self, policy_name: str, binding_name: str, *, param_name: str | None = None, param_selects_all: bool = False
    ) -> bool:
        self.admission_checks.append((policy_name, binding_name, param_name))
        return self.admission_confined and policy_name not in self.admission_missing

    def list_cell_namespaces(self) -> dict[str, str]:
        return {}

    def capacity_inputs(
        self, *, csi_driver: str
    ) -> tuple[dict[str, int | None], dict[str, int], dict[str, int], set[str]]:
        return CapacityObservation()

    # Per-node (allocatable, reserved) memory bytes for the image-view fit check;
    # an empty map claims no node, a raise on the call a failed API read.
    node_memory_map: dict[str, tuple[int, int]] | None = None
    node_memory_fails = False

    def node_memory(self) -> dict[str, tuple[int, int, dict[str, int]]]:
        """The real read's shape: the map supplies other pods' pressure, and each cell pod

        pinned to a node reserves what its applied StatefulSet requests, as the scheduler
        accounts it. `node_memory_job_pods` adds (cell_id, node, mib) rows that count in
        reserved but never in the cell's own request, as a Job's pod reads.
        """
        if self.node_memory_fails:
            raise TimeoutError("the API server did not answer")
        out: dict[str, tuple[int, int, dict[str, int]]] = {}
        nodes = set(self.node_memory_map or {})
        nodes |= {node for _cell, node, _mib in getattr(self, "node_memory_job_pods", [])}
        for node in sorted(nodes):
            allocatable, reserved = (self.node_memory_map or {}).get(node, (0, 0))
            cells: dict[str, int] = {}
            for cell_id, observation in self.observations.items():
                if (observation.pv_node or observation.pod_node) != node:
                    continue
                manifest = self.applied.get(("exo-cell-" + cell_id, "StatefulSet", "cell"))
                if manifest is None:
                    continue
                containers = manifest.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
                request = (containers[0].get("resources", {}).get("requests", {}) or {}).get("memory") if containers else None
                if not request:
                    continue
                cells[cell_id] = memory_mib(request) * 1024 * 1024
                reserved += cells[cell_id]
            for _cell_id, pod_node, mib in getattr(self, "node_memory_job_pods", []):
                if pod_node == node:
                    reserved += mib * 1024 * 1024
            out[node] = (allocatable, reserved, cells)
        return out

    def local_capacity_inputs(self, local) -> LocalCapacityObservation:
        return LocalCapacityObservation()

    def scrape_pod_metrics(self, namespace: str, selector: str, port: int) -> dict[str, str]:
        return {}

    def list_break_glass_bindings(self, role: str, ttl_label: str) -> list:
        return []

    def read_cell_readiness(self, addresses: dict[str, str]) -> dict[str, bytes]:
        return {cell: body for cell, body in self.readiness.items() if cell in addresses}

    def read_target_readiness(self, addresses: dict[str, str]) -> dict[str, bytes]:
        self.target_reads.extend(sorted(addresses))
        self.target_read_batches.append(sorted(addresses))
        return {cell: body for cell, body in self.target_readiness.items() if cell in addresses}

    def read_cell_traffic_history(self, addresses: dict[str, str]) -> dict[str, bytes]:
        self.history_reads.extend(sorted(addresses))
        return {cell: body for cell, body in self.histories.items() if cell in addresses}

    def patch_statefulset_annotations(self, namespace: str, annotations: dict[str, str | None]) -> None:
        # The live object: a patch sets or removes these keys, whichever manager wrote them.
        self.events.append(("patch_annotations", namespace, dict(annotations)))
        statefulset = self.applied.get((namespace, "StatefulSet", "cell"))
        if statefulset is None:
            return
        live = statefulset["metadata"]["annotations"]
        owned = self.patch_owned.setdefault(namespace, set())
        for key, value in annotations.items():
            if value is None:
                live.pop(key, None)
                owned.discard(key)
            elif live.get(key) != value:
                # An update owns the fields whose value it changed.
                live[key] = value
                owned.add(key)

    def read_secret_value(self, namespace: str, name: str, key: str) -> str:
        return "https://receiver.example/alerts/token"

    def read_cell_deletions(self) -> dict[str, str] | None:
        return None if self.cell_deletions is None else dict(self.cell_deletions)

    def apply_cell_deletions(self, manifest: dict) -> None:
        self.cell_deletions = dict(manifest["data"])

    def list_node_snapshots(self) -> list[datetime | None]:
        self.node_snapshot_listings += 1
        if self.node_snapshot_listing_fails:
            raise OSError("etcdsnapshotfiles list failed")
        return list(self.node_snapshots)


def _secrets_config() -> reconcile.SecretsConfig:
    return reconcile.SecretsConfig(
        cell_token_key_current=b"c" * 32,
        cell_token_key_previous=None,
        cell_token_key_version=1,
        cell_token_key_previous_version=None,
        backup_master_keys={1: b"m" * 32},
        backup_master_key_current_version=1,
        staging_key_id="staging-key-id",
        staging_application_key="staging-key-secret",
    )


def _cluster_config() -> reconcile.ClusterConfig:
    return reconcile.ClusterConfig(
        object_storage_bucket="exomem-cloud-backups",
        cell_data_backup_bucket="cell-backups-locked",
        cell_data_staging_bucket="cell-staging",
        cell_data_endpoint="https://s3.cell-data.example",
    )


async def _seed_cell(cell_db: CellDatabase, cell_id: str, tenant_id: str, *, desired_state: str = "running") -> None:
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        tenant = await insert_tenant(owner, tenant_id)
        await owner.execute(
            "INSERT INTO exomem_cloud_cells (cell_id, tenant_id, desired_state) VALUES ($1, $2, $3)",
            cell_id,
            tenant,
            desired_state,
        )
        await owner.execute(
            "INSERT INTO exomem_cloud_settings (key, value) VALUES ('cell_image', to_jsonb($1::text)) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", IMAGE_A
        )
    finally:
        await owner.close()


async def test_new_cell_is_applied_and_converges_to_running(cell_db: CellDatabase) -> None:
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    hetzner = FakeHetznerVolumeProvider()
    now = datetime(2026, 1, 1, tzinfo=UTC)

    try:
        await reconcile.reconcile_once(
            connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now
        )
        rows = await db.select_all_rows(connection)
        assert rows[0].observed_state == "provisioning"
        namespace = namespace_name("aaaaaaaaaaaaaaaa")
        assert (namespace, "StatefulSet", "cell") in cluster.applied
        assert ("", "Namespace", namespace) in cluster.applied
        assert rows[0].b2_key_id is None  # cellctl mints no key (D9); the custodian does
        assert rows[0].backup_key_wrapped is not None

        # Simulate the pod becoming ready on the StatefulSet the first pass applied.
        cluster.observations["aaaaaaaaaaaaaaaa"] = _observed_from_applied(cluster, "aaaaaaaaaaaaaaaa")
        await reconcile.reconcile_once(
            connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now
        )
        rows = await db.select_all_rows(connection)
        assert rows[0].observed_state == "running"
        assert rows[0].ready is True
        assert rows[0].observed_image == IMAGE_A

        rollout = await db.read_rollout(connection)
        assert rollout.last_good_image == IMAGE_A
    finally:
        await connection.close()


async def _give_an_old_cells_key(connection, cell_id: str = "aaaaaaaaaaaaaaaa", secret: str = "old-key-secret") -> str:
    """The per-cell key a cell created before D9 still holds: stored wrapped, like cellctl once minted it."""

    wrapped = wrap_secret(b"m" * 32, secret.encode(), cell_id=cell_id, column="b2_key_wrapped", key_version=1)
    await connection.execute(
        "UPDATE exomem_cloud_cells SET b2_key_id='old-key-id', b2_key_wrapped=$1, b2_key_version=1 WHERE cell_id=$2",
        wrapped, cell_id)
    return "old-key-id"


async def test_an_old_cells_stored_key_reaches_its_secret_unchanged_across_passes(cell_db: CellDatabase) -> None:
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    hetzner = FakeHetznerVolumeProvider()
    now = datetime(2026, 1, 1, tzinfo=UTC)

    try:
        key_id = await _give_an_old_cells_key(connection)
        for _ in range(2):
            await reconcile.reconcile_once(
                connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now
            )
            secret = cluster.applied[(namespace_name("aaaaaaaaaaaaaaaa"), "Secret", "cell-credentials")]
            assert base64.b64decode(secret["data"]["b2-key-id"]).decode() == key_id
            assert base64.b64decode(secret["data"]["b2-key-secret"]).decode() == "old-key-secret"
            assert (await db.select_all_rows(connection))[0].b2_key_id == key_id
    finally:
        await connection.close()


async def test_a_new_cells_secret_carries_no_object_store_key(cell_db: CellDatabase) -> None:
    """D9: the custodian's Secret is the only place a new cell's key lives, never cell-credentials."""

    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    try:
        await _pass(connection, cluster, datetime(2026, 1, 1, tzinfo=UTC))
        secret = cluster.applied[(namespace_name("aaaaaaaaaaaaaaaa"), "Secret", "cell-credentials")]
        assert not {"b2-key-id", "b2-key-secret"} & set(secret["data"])
    finally:
        await connection.close()


async def _backup_job(connection, cluster: FakeClusterGateway, cell_id: str) -> dict:
    """Drive a cell through its nightly backup hold and return the Job cellctl ran."""

    window = datetime(2026, 1, 1, 2, tzinfo=UTC)
    for _ in range(3):
        await _pass(connection, cluster, window - timedelta(hours=3))
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
    await _pass(connection, cluster, window)
    cluster.observations[cell_id] = _observed_from_applied(
        cluster, cell_id, pod_exists=False, pod_uses_volume=False, pod_ready=False)
    await _pass(connection, cluster, window + timedelta(minutes=1))
    return cluster.jobs[-1]


def _job_env(job: dict) -> dict:
    env = job["spec"]["template"]["spec"]["containers"][0]["env"]
    return {entry["name"]: entry.get("value") or entry["valueFrom"]["secretKeyRef"] for entry in env}


async def test_a_new_cells_backup_job_reads_the_custodians_secret_and_the_locked_bucket(cell_db: CellDatabase) -> None:
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    try:
        env = _job_env(await _backup_job(connection, FakeClusterGateway(), "aaaaaaaaaaaaaaaa"))
        assert env["RESTIC_REPOSITORY"] == "s3:https://s3.cell-data.example/cell-backups-locked/cells/aaaaaaaaaaaaaaaa"
        assert env["AWS_ACCESS_KEY_ID"] == {"name": "cell-object-store-key", "key": "keyId"}
        assert env["AWS_SECRET_ACCESS_KEY"] == {"name": "cell-object-store-key", "key": "applicationKey"}
    finally:
        await connection.close()


async def test_an_old_cells_backup_job_keeps_its_stored_key_and_the_founder_bucket(cell_db: CellDatabase) -> None:
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    try:
        await _give_an_old_cells_key(connection)
        env = _job_env(await _backup_job(connection, FakeClusterGateway(), "aaaaaaaaaaaaaaaa"))
        assert env["RESTIC_REPOSITORY"].endswith("/exomem-cloud-backups/cells/aaaaaaaaaaaaaaaa")
        assert not env["RESTIC_REPOSITORY"].startswith("s3:https://s3.cell-data.example")
        assert env["AWS_ACCESS_KEY_ID"] == {"name": "cell-credentials", "key": "b2-key-id"}
        assert env["AWS_SECRET_ACCESS_KEY"] == {"name": "cell-credentials", "key": "b2-key-secret"}
    finally:
        await connection.close()


def _job_retention(job: dict) -> str:
    container = job["spec"]["template"]["spec"]["containers"][0]
    command = container["command"] + container.get("args", [])
    return command[command.index("--retention") + 1]


async def _two_passes_of_one_backup_hold(connection, cluster: FakeClusterGateway, change_between_passes) -> list[str]:
    """Run a qualified fleet's nightly backup hold through two passes that render the backup Job, and return the
    retention of each. Between them the second pass observes the Job the first one created, as ClusterClient does."""

    config = dataclasses.replace(_cluster_config(), require_qualified_images=True)
    window = datetime(2026, 1, 1, 2, tzinfo=UTC)
    cell_id = "aaaaaaaaaaaaaaaa"
    hetzner = FakeHetznerVolumeProvider()
    stopped = {"pod_exists": False, "pod_uses_volume": False, "pod_ready": False}
    for now in (window - timedelta(hours=3),) * 3 + (window, window + timedelta(minutes=1)):
        await reconcile.reconcile_once(connection, cluster, hetzner, _secrets_config(), config, now=now)
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id, **(stopped if now >= window else {}))
    first = _job_retention(cluster.jobs[-1])
    change_between_passes()
    cluster.observations[cell_id] = _observed_from_applied(
        cluster, cell_id, backup_job_running=True, backup_job_retention=first, **stopped)
    await reconcile.reconcile_once(
        connection, cluster, hetzner, _secrets_config(), config, now=window + timedelta(minutes=2))
    return [first, _job_retention(cluster.jobs[-1])]


async def test_a_qualified_fleet_backs_up_hourly_once_the_record_sets_the_floor(cell_db: CellDatabase) -> None:
    # The floor reaches the Job cellctl creates: admission refuses a daily backup under it, so a Job that
    # still said daily would be refused and the cell would never back up.
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    cluster.retention_floor = "hourly"
    try:
        assert await _two_passes_of_one_backup_hold(connection, cluster, lambda: None) == ["hourly", "hourly"]
        assert cluster.retention_floor_reads == 1
    finally:
        await connection.close()


async def test_a_backup_hold_keeps_hourly_when_a_failed_read_clears_on_the_next_pass(cell_db: CellDatabase) -> None:
    # A failed read renders hourly. A later pass that read daily would change the Job's immutable template,
    # and the apiserver's 422 would park the cell for the rest of the hold.
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    cluster.retention_floor_read_fails = True

    def the_read_recovers_with_no_floor() -> None:
        cluster.retention_floor_read_fails = False

    try:
        assert await _two_passes_of_one_backup_hold(
            connection, cluster, the_read_recovers_with_no_floor) == ["hourly", "hourly"]
    finally:
        await connection.close()


async def test_a_backup_hold_keeps_daily_when_the_operator_sets_the_floor_during_it(cell_db: CellDatabase) -> None:
    # The Job that already runs keeps the retention it started with; the floor applies from the next hold.
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()

    def the_operator_sets_the_floor() -> None:
        cluster.retention_floor = "hourly"

    try:
        assert await _two_passes_of_one_backup_hold(
            connection, cluster, the_operator_sets_the_floor) == ["daily", "daily"]
    finally:
        await connection.close()


async def _converged_cell(connection, cluster: FakeClusterGateway, now: datetime) -> None:
    hetzner = FakeHetznerVolumeProvider()
    await reconcile.reconcile_once(connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now)
    cluster.observations["aaaaaaaaaaaaaaaa"] = _observed_from_applied(cluster, "aaaaaaaaaaaaaaaa")
    await reconcile.reconcile_once(connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now)


async def test_paid_size_waits_for_real_claim_capacity_before_its_generation_is_satisfied(cell_db: CellDatabase) -> None:
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "paid-resize")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    app = await asyncpg.connect(cell_db.dsn(role="substrate_app"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    try:
        await _converged_cell(connection, cluster, now)
        await app.execute("UPDATE exomem_cloud_cells SET storage_gib=20 WHERE cell_id='aaaaaaaaaaaaaaaa'")
        cluster.observations["aaaaaaaaaaaaaaaa"] = _observed_from_applied(
            cluster, "aaaaaaaaaaaaaaaa", pvc_resource_version="41", pvc_capacity_bytes=10 * 1024**3,
        )
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(), now=now)
        pending = (await db.select_all_rows(connection))[0]
        claim = cluster.applied[(namespace_name("aaaaaaaaaaaaaaaa"), "PersistentVolumeClaim", "cell-data")]
        assert claim["spec"]["resources"]["requests"]["storage"] == "20Gi"
        assert pending.observed_storage_capacity_bytes == 10 * 1024**3
        assert pending.observed_storage_generation is None
        cluster.observations["aaaaaaaaaaaaaaaa"] = _observed_from_applied(
            cluster, "aaaaaaaaaaaaaaaa", pvc_resource_version="42", pvc_capacity_bytes=20 * 1024**3,
        )
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(), now=now + timedelta(seconds=1))
        expanded = (await db.select_all_rows(connection))[0]
        assert expanded.observed_storage_capacity_bytes == 20 * 1024**3
        assert expanded.observed_storage_generation == expanded.generation
        assert expanded.observed_storage_pvc_uid == "pvc-uid-1"
    finally:
        await app.close()
        await connection.close()


async def _delete_through_its_namespace(connection, cell_db, cluster, memory, now) -> None:
    """Request the cell's deletion and run passes until its namespace, PV and volume are gone."""

    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute("UPDATE exomem_cloud_cells SET desired_state = 'deleted' WHERE cell_id = 'aaaaaaaaaaaaaaaa'")
    finally:
        await owner.close()
    await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(),
                                   _cluster_config(), now=now, memory=memory)
    assert namespace_name("aaaaaaaaaaaaaaaa") in cluster.deleted_namespaces
    assert (await db.select_all_rows(connection))[0].observed_state == "deleting"
    cluster.observations["aaaaaaaaaaaaaaaa"] = ClusterObservation()


@pytest.fixture
def delivered(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """The cleanup alerts sent, as (name, active)."""

    sent: list[tuple[str, bool]] = []

    def deliver(url: str, *, alert: str, active: bool, observed_at: datetime) -> None:
        if alert.startswith(alerts.CLEANUP_PENDING_ALERT):
            sent.append((alert, active))

    monkeypatch.setattr(alerts, "deliver", deliver)
    return sent


@pytest.fixture
def staging(monkeypatch: pytest.MonkeyPatch) -> FakeS3:
    """The staging bucket at its SDK boundary: empty until a test stages something."""

    store = FakeS3()
    monkeypatch.setattr(reconcile, "_staging_s3_client", store.client)
    return store


@pytest.mark.parametrize("old_cell", [True, False], ids=["old cell", "new cell"])
async def test_a_cells_deletion_empties_its_staged_exports_and_imports_then_reports_an_old_cells_pending_cleanup(
    cell_db: CellDatabase, delivered: list[tuple[str, bool]], staging: FakeS3, monkeypatch: pytest.MonkeyPatch,
    old_cell: bool,
) -> None:
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster, memory = FakeClusterGateway(), reconcile.LoopMemory()
    config = dataclasses.replace(_cluster_config(), alert_delivery_secret=("ns", "alerts", "url"))
    now = datetime(2026, 1, 1, tzinfo=UTC)
    locked_listing, listed = FakeB2(), []

    def list_object_versions(prefix: str) -> list:
        listed.append(prefix)
        return []

    monkeypatch.setattr(locked_listing, "list_object_versions", list_object_versions)

    async def passes() -> None:
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), config,
                                       now=now, memory=memory, backup_listing=locked_listing)

    try:
        cluster.observations["aaaaaaaaaaaaaaaa"] = _served()
        if old_cell:
            await _give_an_old_cells_key(connection)
        await passes()
        staging.versions["cells/aaaaaaaaaaaaaaaa/exports/archive"] = [("v1", b"ciphertext")]
        staging.uploads["u1"] = {"key": "cells/aaaaaaaaaaaaaaaa/imports/archive", "parts": {}}
        staging.versions["cells/bbbbbbbbbbbbbbbb/exports/archive"] = [("v2", b"another cell's")]
        await _delete_through_its_namespace(connection, cell_db, cluster, memory, now)

        await passes()  # the namespace is gone: its staged exports and imports go first
        assert (staging.uploads, list(staging.versions)) == ({}, ["cells/bbbbbbbbbbbbbbbb/exports/archive"])
        assert delivered == []

        await passes()  # nothing stands between the cell and its deletion
        row = (await db.select_all_rows(connection))[0]
        # Only an old cell's old bucket is the operator's to clean; the executors purge a new cell's prefixes.
        # The old cell keeps its key ID as its mark, never its wrapped key.
        assert (row.observed_state, row.b2_key_id, row.b2_key_wrapped, row.backup_key_wrapped) == (
            "deleted", "old-key-id" if old_cell else None, None, None)
        assert delivered == ([("cell-storage-cleanup-pending-aaaaaaaaaaaaaaaa", True)] if old_cell else [])
        # The locked bucket holds none of an old cell's backups, so counting its versions says nothing for one.
        assert listed == ([] if old_cell else ["cells/aaaaaaaaaaaaaaaa/"])
    finally:
        await connection.close()


@pytest.mark.parametrize("old_cell", [True, False], ids=["old cell", "new cell"])
async def test_a_restarted_cellctl_raises_the_cleanup_alert_again_only_for_an_old_cell_deleted_before_the_restart(
    cell_db: CellDatabase, delivered: list[tuple[str, bool]], staging: FakeS3, old_cell: bool,
) -> None:
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster, memory = FakeClusterGateway(), reconcile.LoopMemory()
    config = dataclasses.replace(_cluster_config(), alert_delivery_secret=("ns", "alerts", "url"))
    now = datetime(2026, 1, 1, tzinfo=UTC)

    async def passes(memory: reconcile.LoopMemory) -> None:
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=now, memory=memory)

    try:
        cluster.observations["aaaaaaaaaaaaaaaa"] = _served()
        if old_cell:
            await _give_an_old_cells_key(connection)
        await passes(memory)
        await _delete_through_its_namespace(connection, cell_db, cluster, memory, now)
        await passes(memory)
        await passes(memory)
        alerted = [("cell-storage-cleanup-pending-aaaaaaaaaaaaaaaa", True)] if old_cell else []
        assert delivered == alerted
        delivered.clear()

        await passes(reconcile.LoopMemory())  # the restart: nothing but the database row remembers the cell

        assert delivered == alerted
    finally:
        await connection.close()


def _row(**overrides: object) -> CellRow:
    defaults: dict[str, object] = dict(
        cell_id="aaaaaaaaaaaaaaaa",
        tenant_id=tenant_uuid("tenant-a"),
        storage_gib=10,
        rollout_priority=1,
        desired_state="deleted",
        desired_image=None,
        generation=1,
        volume_id=None,
        b2_key_id=None,
    )
    defaults.update(overrides)
    return CellRow(**defaults)


async def test_namespace_deletion_does_not_wait_for_later_absence_checks(
    cell_db: CellDatabase, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a", desired_state="deleted")
    cluster = FakeClusterGateway()
    cluster.observations[cell_id] = _served()

    def unavailable(*args: object) -> bool:
        raise RuntimeError("later deletion service unavailable")

    monkeypatch.setattr(cluster, "cell_volumes_absent", unavailable)
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    try:
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(),
            _secrets_config(), _cluster_config(),
        )
        assert namespace_name(cell_id) in cluster.deleted_namespaces
        row = (await db.select_all_rows(connection))[0]
        assert row.observed_state == "deleting"
        assert row.ready is False
    finally:
        await connection.close()


@pytest.mark.parametrize("remaining_storage", ["pv", "volume", "staging"])
def test_deletion_proofs_stop_at_first_remaining_resource(
    remaining_storage: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cluster = FakeClusterGateway()
    hetzner = FakeHetznerVolumeProvider()
    store = FakeS3()
    staging = StagedObjects(store.client(None, "staging-key", "secret"), "staging-bucket")
    row = _row(volume_id="vol-1", b2_key_id="key-1", b2_key_wrapped=b"wrapped")

    def unavailable(*args: object) -> bool:
        raise RuntimeError("later deletion service unavailable")

    if remaining_storage == "pv":
        cluster.pv_claims.add(namespace_name(row.cell_id))
        monkeypatch.setattr(hetzner, "get_volume", unavailable)
    elif remaining_storage == "volume":
        hetzner.add_volume(VolumeInfo(volume_id="vol-1", server_id="node-1", labels={}))
    else:
        store.versions[f"cells/{row.cell_id}/exports/archive"] = [("v1", b"ciphertext")]

    def staging_for() -> StagedObjects:
        if remaining_storage != "staging":
            unavailable()
        return staging

    observation = _augment_deletion_observation(
        ClusterObservation(), row, cluster, hetzner, staging=staging_for,
    )
    assert observation.namespace_absent_confirmed is True
    assert observation.pv_absent_confirmed is (remaining_storage == "staging")
    assert observation.staging_objects_absent_confirmed is False


def test_namespace_absence_requires_both_cell_namespace_names() -> None:
    cluster = FakeClusterGateway()
    row = _row(volume_id=None)

    for remaining in (ClusterObservation(namespace_exists=True), ClusterObservation(namespace_twin_exists=True)):
        observation = _augment_deletion_observation(remaining, row, cluster, FakeHetznerVolumeProvider())
        assert observation.namespace_absent_confirmed is False, remaining
        assert observation.pv_absent_confirmed is False, remaining
    assert _augment_deletion_observation(
        ClusterObservation(), row, cluster, FakeHetznerVolumeProvider()
    ).namespace_absent_confirmed is True


def test_a_twin_namespace_is_an_identity_conflict() -> None:
    row = _row()
    observation = ClusterObservation(namespace_exists=True, namespace_cell_label=row.cell_id, namespace_twin_exists=True)

    assert _identity_conflict(row, observation, _cluster_config().storage) is True


def test_pv_absence_check_blocks_on_a_pv_still_claimed_by_the_namespace() -> None:
    # D10 amendment: a PV whose claimRef still names the cell's namespace
    # blocks deletion even though no Hetzner volume id was ever recorded.
    cluster = FakeClusterGateway()
    namespace = namespace_name("aaaaaaaaaaaaaaaa")
    cluster.pv_claims.add(namespace)
    row = _row(volume_id=None)
    observation = _augment_deletion_observation(
        ClusterObservation(), row, cluster, FakeHetznerVolumeProvider()
    )
    assert observation.pv_absent_confirmed is False


def test_pv_absence_check_blocks_on_a_hetzner_volume_still_present() -> None:
    # Keeps the pre-existing Hetzner-volume-by-id check working alongside
    # the new claimRef check: no PV claims the namespace, but the Hetzner
    # volume itself has not been confirmed gone.
    cluster = FakeClusterGateway()
    hetzner = FakeHetznerVolumeProvider()
    hetzner.add_volume(VolumeInfo(volume_id="vol-1", server_id="node-1", labels={}))
    row = _row(volume_id="vol-1")
    observation = _augment_deletion_observation(ClusterObservation(), row, cluster, hetzner)
    assert observation.pv_absent_confirmed is False


def test_pv_absence_check_passes_when_neither_check_finds_anything() -> None:
    cluster = FakeClusterGateway()
    row = _row(volume_id=None)
    observation = _augment_deletion_observation(
        ClusterObservation(), row, cluster, FakeHetznerVolumeProvider()
    )
    assert observation.pv_absent_confirmed is True


async def test_a_converged_ready_cell_is_still_considered_for_its_nightly_backup(
    cell_db: CellDatabase,
) -> None:
    # Regression: reconcile_once's per-row skip was gated on row.is_dirty()
    # alone. A converged, ready row is never "dirty" by generation or
    # readiness, but a nightly backup is a time-based trigger unrelated to
    # dirtiness -- the old gate silently skipped decide() forever for any
    # cell that had ever finished converging, so a nightly backup could
    # never actually start. Found live against a real K3s cluster in 3.10.
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    hetzner = FakeHetznerVolumeProvider()
    now = datetime(2026, 1, 1, 3, tzinfo=UTC)  # inside the default 02:00-05:00 backup window

    try:
        # Converge to running, ready -- exactly the pre-existing
        # "test_new_cell_is_applied_and_converges_to_running" shape.
        await reconcile.reconcile_once(
            connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now
        )
        cluster.observations["aaaaaaaaaaaaaaaa"] = _observed_from_applied(cluster, "aaaaaaaaaaaaaaaa")
        await reconcile.reconcile_once(
            connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now
        )
        rows = await db.select_all_rows(connection)
        assert rows[0].observed_state == "running"
        assert rows[0].ready is True
        assert rows[0].is_dirty() is False  # the exact condition the old gate mis-skipped on

        # A third pass, same clean/ready observation, same "now": with
        # last_backup_at still NULL, a nightly backup is due right now.
        await reconcile.reconcile_once(
            connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now
        )
        rows = await db.select_all_rows(connection)
        assert rows[0].hold_kind == "backup"
    finally:
        await connection.close()


IMAGE_B = "registry.example/cell@sha256:" + "b" * 64


async def test_a_converged_ready_cell_is_still_considered_for_a_fresh_upgrade(
    cell_db: CellDatabase,
) -> None:
    # Regression: the same is_dirty()-gated skip that hid the nightly-backup
    # bug above also hid a D6 upgrade start. A converged, ready row is
    # exactly what select_upgrade_candidates() picks -- but the per-row skip
    # ran before decide() ever saw start_upgrade=True, so a new cell_image
    # setting could sit there forever with the upgrade candidate chosen but
    # never actually started. Found live against a real K3s cluster in 3.10.
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    hetzner = FakeHetznerVolumeProvider()
    now = datetime(2026, 1, 1, tzinfo=UTC)

    try:
        # Converge to running, ready on IMAGE_A -- same shape as above.
        await reconcile.reconcile_once(
            connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now
        )
        cluster.observations["aaaaaaaaaaaaaaaa"] = _observed_from_applied(cluster, "aaaaaaaaaaaaaaaa")
        await reconcile.reconcile_once(
            connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now
        )
        rows = await db.select_all_rows(connection)
        assert rows[0].observed_state == "running"
        assert rows[0].ready is True
        assert rows[0].is_dirty() is False  # the exact condition the old gate mis-skipped on

        # A new target image lands; a third pass, same clean/ready
        # observation, must still start the upgrade rather than skip it.
        # (last_backup_at is set first so a nightly backup isn't *also* due
        # this same pass -- that has its own, higher-precedence hold and
        # would mask the exact skip this test targets.)
        owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
        try:
            await owner.execute(
                "UPDATE exomem_cloud_cells SET last_backup_at = $1 WHERE cell_id = $2", now, "aaaaaaaaaaaaaaaa"
            )
            await owner.execute(
                "INSERT INTO exomem_cloud_settings (key, value) VALUES ('cell_image', to_jsonb($1::text)) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", IMAGE_B
            )
        finally:
            await owner.close()
        await reconcile.reconcile_once(
            connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now
        )
        rows = await db.select_all_rows(connection)
        assert rows[0].hold_kind == "upgrade"
    finally:
        await connection.close()


async def test_run_loop_wakes_on_an_insert_notification_for_a_fresh_row(
    cell_db: CellDatabase,
) -> None:
    """C1 awareness: the schema's exomem_cloud_cells_notify_insert trigger
    pg_notifies on channel db.NOTIFY_CHANNEL for every INSERT, including a
    brand-new cell's row -- generation 1 (the column default) and
    observed_state NULL (no default; the row has never been observed),
    exactly the "generation-1 row with no observed state" case. This proves
    reconcile.run_loop's LISTEN (not just its poll) is what picks up a cell
    created after the loop is already running: the row must converge to
    "provisioning" well inside the poll interval, not only after the poll
    timeout would eventually retry anyway.
    """

    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute(
            "INSERT INTO exomem_cloud_settings (key, value) VALUES ('cell_image', to_jsonb($1::text)) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", IMAGE_A
        )
    finally:
        await owner.close()

    cluster = FakeClusterGateway()
    hetzner = FakeHetznerVolumeProvider()
    task = asyncio.create_task(
        reconcile.run_loop(
            cell_db.dsn(role="exomem_cellctl"),
            cluster,
            hetzner,
            _secrets_config(),
            _cluster_config(),
        )
    )
    try:
        # Let the loop's first pass (an empty table -- nothing to do) finish
        # and its listener attach, so the INSERT below is what wakes it,
        # not the unconditional first pass every run_loop makes on startup.
        await asyncio.sleep(0.2)

        owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
        try:
            tenant = await insert_tenant(owner, "tenant-notify")
            await owner.execute(
                "INSERT INTO exomem_cloud_cells (cell_id, tenant_id, desired_state) "
                "VALUES ('ffffffffffffffff', $1, 'running')",
                tenant,
            )
        finally:
            await owner.close()

        connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
        try:
            deadline = time.monotonic() + 2.0  # well inside the poll interval
            observed = None
            while time.monotonic() < deadline:
                rows = await db.select_all_rows(connection)
                match = next((r for r in rows if r.cell_id == "ffffffffffffffff"), None)
                if match is not None and match.observed_state == "provisioning":
                    observed = match
                    break
                await asyncio.sleep(0.05)
            assert observed is not None, (
                "the fresh row's INSERT notification did not wake run_loop in time"
            )
        finally:
            await connection.close()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


class _RaisingObserveGateway(FakeClusterGateway):
    """H4: one row's observe() raises; every other row must still be
    processed and capacity must still be published."""

    def __init__(self, raising_cell_id: str) -> None:
        super().__init__()
        self._raising_cell_id = raising_cell_id
        self.capacity_written = False

    def observe(self, cell_id: str, namespace: str) -> ClusterObservation:
        if cell_id == self._raising_cell_id:
            raise RuntimeError("simulated observe() failure")
        return super().observe(cell_id, namespace)

    def capacity_inputs(self, *, csi_driver: str):
        self.capacity_written = True
        return CapacityObservation(nodes=roomy_nodes("node-1"), allocatable={"node-1": 10}, attachments_used={"node-1": 2}, non_cell_attachments={"node-1": 0})


async def test_one_rows_observe_failure_does_not_abort_the_other_rows_or_capacity(
    cell_db: CellDatabase,
) -> None:
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")  # will raise on observe()
    await _seed_cell(cell_db, "bbbbbbbbbbbbbbbb", "tenant-b")  # must still converge
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _RaisingObserveGateway("aaaaaaaaaaaaaaaa")
    hetzner = FakeHetznerVolumeProvider()
    now = datetime(2026, 1, 1, 3, tzinfo=UTC)

    try:
        await reconcile.reconcile_once(
            connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now
        )
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        # The healthy row still converged and applied.
        assert rows["bbbbbbbbbbbbbbbb"].observed_state == "provisioning"
        namespace_b = namespace_name("bbbbbbbbbbbbbbbb")
        assert (namespace_b, "StatefulSet", "cell") in cluster.applied
        # The raising row was simply skipped this pass, not fatal to anything.
        assert rows["aaaaaaaaaaaaaaaa"].observed_state is None
        # Capacity is still published at the end of the pass regardless.
        assert cluster.capacity_written is True
        capacity_row = await connection.fetchrow(
            "SELECT cell_slots, attachments_used FROM exomem_cloud_capacity WHERE node = 'node-1'"
        )
        assert capacity_row is not None
        # allocatable=10, non_cell_attachments=0, headroom=0 -> cell_slots=10;
        # attachments_used is published as observed, not subtracted again.
        assert capacity_row["cell_slots"] == 10
        assert capacity_row["attachments_used"] == 2
    finally:
        await connection.close()


async def test_one_rows_apply_failure_does_not_abort_the_other_rows(cell_db: CellDatabase) -> None:
    # H4's other half: a row that raises while being decided/applied (not
    # just observed) must not take any other row down with it either.
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    await _seed_cell(cell_db, "bbbbbbbbbbbbbbbb", "tenant-b")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))

    class _RaisingApplyGateway(FakeClusterGateway):
        def apply_all(self, manifests: list[dict]) -> None:
            for manifest in manifests:
                if manifest["metadata"].get("namespace") == namespace_name("aaaaaaaaaaaaaaaa"):
                    raise RuntimeError("simulated apply() failure")
            super().apply_all(manifests)

    cluster = _RaisingApplyGateway()
    hetzner = FakeHetznerVolumeProvider()
    now = datetime(2026, 1, 1, 3, tzinfo=UTC)

    try:
        await reconcile.reconcile_once(
            connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now
        )
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        assert rows["bbbbbbbbbbbbbbbb"].observed_state == "provisioning"
        assert (namespace_name("bbbbbbbbbbbbbbbb"), "StatefulSet", "cell") in cluster.applied
    finally:
        await connection.close()


async def test_self_check_skips_the_whole_pass_when_the_admission_policy_is_missing(
    cell_db: CellDatabase,
) -> None:
    # D4: without cellctl's own admission confinement in place, its
    # ClusterRole is close to cluster-admin. Do nothing rather than act
    # unconfined -- Helm can install the Deployment before the policy.
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    cluster.admission_confined = False
    hetzner = FakeHetznerVolumeProvider()
    now = datetime(2026, 1, 1, 3, tzinfo=UTC)

    try:
        await reconcile.reconcile_once(
            connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=now
        )
        assert cluster.applied == {}
        rows = await db.select_all_rows(connection)
        assert rows[0].observed_state is None  # untouched -- nothing ran this pass
    finally:
        await connection.close()


async def test_run_loop_reconnects_after_its_database_session_is_killed(
    cell_db: CellDatabase,
) -> None:
    """H6: run_loop must not spin forever on a dead connection. Killing its
    own backend mid-flight must be followed by a reconnect (with the
    single-writer lock and LISTEN both re-established) and a full pass, not
    silence until the test's own timeout."""

    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute(
            "INSERT INTO exomem_cloud_settings (key, value) VALUES ('cell_image', to_jsonb($1::text)) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", IMAGE_A
        )
    finally:
        await owner.close()

    cluster = FakeClusterGateway()
    hetzner = FakeHetznerVolumeProvider()
    task = asyncio.create_task(
        reconcile.run_loop(
            cell_db.dsn(role="exomem_cellctl"),
            cluster,
            hetzner,
            _secrets_config(),
            _cluster_config(),
        )
    )
    try:
        await asyncio.sleep(0.3)  # let the loop connect, lock and complete its first pass

        admin = await asyncpg.connect(cell_db.server.admin_dsn)
        try:
            # Mirror conftest.py's _drop_cell_db exactly: a plain (non-
            # aggregate) query with only `pid <> pg_backend_pid()` as a
            # guard. Postgres does not guarantee qual evaluation order, and
            # wrapping this in count(*)/fetchval (even with an extra
            # `usename =` qual ANDed in) let pg_terminate_backend(pid) fire
            # for this connection's own row before the guard was checked --
            # this backend killed itself the first two times this test was
            # written this way. The two-qual, non-aggregate shape below is
            # the only form proven safe in this suite (it already runs
            # after every single test via the cell_db fixture teardown).
            target_pids = await admin.fetch(
                "SELECT pid FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
                cell_db.name,
            )
            assert len(target_pids) > 0, "no exomem_cellctl backend found to kill"
            await admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = $1 AND pid <> pg_backend_pid()",
                cell_db.name,
            )
        finally:
            await admin.close()

        owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
        try:
            tenant = await insert_tenant(owner, "tenant-reconnect")
            await owner.execute(
                "INSERT INTO exomem_cloud_cells (cell_id, tenant_id, desired_state) "
                "VALUES ('eeeeeeeeeeeeeeee', $1, 'running')",
                tenant,
            )
        finally:
            await owner.close()

        connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
        try:
            deadline = time.monotonic() + 20.0
            observed = None
            while time.monotonic() < deadline:
                rows = await db.select_all_rows(connection)
                match = next((r for r in rows if r.cell_id == "eeeeeeeeeeeeeeee"), None)
                if match is not None and match.observed_state == "provisioning":
                    observed = match
                    break
                await asyncio.sleep(0.2)
            assert observed is not None, "run_loop never resumed after its connection was killed"
        finally:
            await connection.close()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


class _RaisingCapacityGateway(FakeClusterGateway):
    def capacity_inputs(self, *, csi_driver: str):
        raise ValueError("Invalid value for `drivers`, must not be `None`")


async def test_a_capacity_read_failure_does_not_fail_a_pass_whose_rows_succeeded(
    cell_db: CellDatabase,
) -> None:
    await _seed_cell(cell_db, "cccccccccccccccc", "tenant-c")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _RaisingCapacityGateway()
    now = datetime(2026, 1, 1, 3, tzinfo=UTC)

    try:
        old = now - timedelta(hours=1)
        await db.write_capacity(connection, node="worker", cell_slots=2, attachments_used=0, observed_at=old)
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(), now=now
        )
        assert await connection.fetchrow("SELECT cell_slots, observed_at FROM exomem_cloud_capacity WHERE node = 'worker'") == (2, old)
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        assert rows["cccccccccccccccc"].observed_state == "provisioning"
        assert (namespace_name("cccccccccccccccc"), "StatefulSet", "cell") in cluster.applied
    finally:
        await connection.close()


async def test_an_init_deadline_failure_is_observed_every_pass_but_never_re_applied(cell_db: CellDatabase) -> None:
    # D4 "Waiting is normal": the row stays selected, is not re-applied, and
    # recovers to running with the code cleared once its pod is Ready.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await db.write_observed(
            connection,
            cell_id,
            {"observed_state": "failed", "observed_generation": 1, "last_error_code": "INIT_DEADLINE_EXCEEDED"},
        )
        crash_looping = _served(
            pod_ready=False,
            ready_pod_image=None,
            pod_exists=True,
            pod_created_at=now - timedelta(minutes=30),
            statefulset_row_generation=1,
        )
        cluster.observations[cell_id] = crash_looping
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(), now=now
        )
        assert cluster.applied == {}
        row = (await db.select_all_rows(connection))[0]
        assert (row.observed_state, row.last_error_code) == ("failed", "INIT_DEADLINE_EXCEEDED")
        # A settled failure is observed at the idle cadence: one broken
        # tenant must not hold the whole fleet's loop at the fast one.
        assert await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(), now=now
        ) is False

        cluster.observations[cell_id] = _served(pod_exists=True, pod_init_completed=True, statefulset_row_generation=1)
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(), now=now
        )
        assert cluster.applied == {}
        row = (await db.select_all_rows(connection))[0]
        assert (row.observed_state, row.ready, row.last_error_code) == ("running", True, None)
    finally:
        await connection.close()


def _job_manifest(cluster: FakeClusterGateway, name: str) -> dict | None:
    return next((m for m in cluster.jobs if m["metadata"]["name"] == name), None)


def _observed_from_applied(cluster: FakeClusterGateway, cell_id: str, **overrides: object) -> ClusterObservation:
    """What ClusterClient.observe() reports right after the last apply: the
    StatefulSet's own image, replicas and annotations read back, plus a pod
    that is Ready on its update revision unless overridden."""

    from cellctl.k8s_client import _parse_timestamp
    from cellctl.manifests import (
        BACKUP_RETRY_AFTER_ANNOTATION,
        BACKUP_RETRY_MINUTES_ANNOTATION,
        CANDIDATE_SINCE_ANNOTATION,
        HOLD_ANNOTATION,
        HOLD_STARTED_ANNOTATION,
        MEDIA_EDGE_ACCESS_LABEL,
        PRE_UPGRADE_SNAPSHOT_ANNOTATION,
        PRE_UPGRADE_VOLUME_SNAPSHOT_ANNOTATION,
        PREVIOUS_IMAGE_ANNOTATION,
        REBUILD_SEEN_ANNOTATION,
        RENDER_DIGEST_ANNOTATION,
        RENDER_DIGEST_APPLIED_AT_ANNOTATION,
        RESTORED_SNAPSHOT_ANNOTATION,
        ROW_GENERATION_ANNOTATION,
        STORE_MIGRATION_ANNOTATION,
        STORE_MOVE_ANNOTATION,
        STORE_RESTORE_POINT_ANNOTATION,
        STORE_SERVED_ANNOTATION,
        TARGET_APPLIED_ANNOTATION,
        UPGRADE_PHASE_ANNOTATION,
        UPGRADE_START_ANNOTATION_KEYS,
        UPGRADE_TARGET_ANNOTATION,
        UPGRADE_WINDOW_ANNOTATION,
        UPGRADE_WINDOW_AT_ANNOTATION,
    )

    statefulset = cluster.applied[(namespace_name(cell_id), "StatefulSet", "cell")]
    annotations = statefulset["metadata"]["annotations"]
    namespace_labels = cluster.applied[("", "Namespace", namespace_name(cell_id))]["metadata"]["labels"]
    image = statefulset["spec"]["template"]["spec"]["containers"][0]["image"]
    running = statefulset["spec"]["replicas"] > 0
    fields: dict[str, object] = dict(
        namespace_exists=True,
        namespace_cell_label=cell_id,
        namespace_media_edge_access=namespace_labels.get(MEDIA_EDGE_ACCESS_LABEL) == "true",
        pvc_bound=True,
        pvc_uid="pvc-uid-1",
        pv_claim_ref_uid="pvc-uid-1",
        pv_storage_class=STORAGE_CLASS,
        statefulset_exists=True,
        statefulset_image=image,
        statefulset_replicas=statefulset["spec"]["replicas"],
        statefulset_hold_kind=annotations.get(HOLD_ANNOTATION),
        statefulset_hold_started_at=_parse_timestamp(annotations.get(HOLD_STARTED_ANNOTATION)),
        statefulset_previous_image=annotations.get(PREVIOUS_IMAGE_ANNOTATION),
        statefulset_pre_upgrade_snapshot=annotations.get(PRE_UPGRADE_SNAPSHOT_ANNOTATION),
        statefulset_pre_upgrade_volume_snapshot=annotations.get(
            PRE_UPGRADE_VOLUME_SNAPSHOT_ANNOTATION
        ),
        # ClusterClient's _snapshot_steps, keyed by the annotation's names:
        # the objects exist once their manifests applied, and the fake
        # reports them ready/bound at once.
        # The snapshot and clone manifests go through run_job, so the fake
        # holds them in `jobs`; it reports them ready and bound at once.
        snapshot_exists=(
            annotations.get(PRE_UPGRADE_VOLUME_SNAPSHOT_ANNOTATION) is not None
            and _job_manifest(cluster, annotations[PRE_UPGRADE_VOLUME_SNAPSHOT_ANNOTATION])
            is not None
        ),
        snapshot_ready=(
            annotations.get(PRE_UPGRADE_VOLUME_SNAPSHOT_ANNOTATION) is not None
            and _job_manifest(cluster, annotations[PRE_UPGRADE_VOLUME_SNAPSHOT_ANNOTATION])
            is not None
        ),
        clone_exists=(
            annotations.get(PRE_UPGRADE_VOLUME_SNAPSHOT_ANNOTATION) is not None
            and _job_manifest(
                cluster,
                "cell-clone"
                + annotations[PRE_UPGRADE_VOLUME_SNAPSHOT_ANNOTATION][len("cell-snapshot") :],
            )
            is not None
        ),
        clone_bound=(
            annotations.get(PRE_UPGRADE_VOLUME_SNAPSHOT_ANNOTATION) is not None
            and _job_manifest(
                cluster,
                "cell-clone"
                + annotations[PRE_UPGRADE_VOLUME_SNAPSHOT_ANNOTATION][len("cell-snapshot") :],
            )
            is not None
        ),
        statefulset_target_applied_at=_parse_timestamp(annotations.get(TARGET_APPLIED_ANNOTATION)),
        statefulset_rebuild_seen_at=_parse_timestamp(annotations.get(REBUILD_SEEN_ANNOTATION)),
        statefulset_restored_snapshot=annotations.get(RESTORED_SNAPSHOT_ANNOTATION),
        # As ClusterClient.observe() reads them: the D6/D8 backup backoff.
        statefulset_backup_retry_after=_parse_timestamp(annotations.get(BACKUP_RETRY_AFTER_ANNOTATION)),
        statefulset_backup_retry_minutes=int(annotations[BACKUP_RETRY_MINUTES_ANNOTATION])
        if BACKUP_RETRY_MINUTES_ANNOTATION in annotations
        else None,
        statefulset_render_digest=annotations.get(RENDER_DIGEST_ANNOTATION),
        statefulset_liveness_timing=_liveness_timing(statefulset),
        statefulset_render_digest_applied_at=_parse_timestamp(annotations.get(RENDER_DIGEST_APPLIED_AT_ANNOTATION)),
        statefulset_row_generation=int(annotations[ROW_GENERATION_ANNOTATION])
        if ROW_GENERATION_ANNOTATION in annotations
        else None,
        catalogue_build_job=annotations.get("exomem.io/catalogue-build-job"),
        catalogue_build_outcome=annotations.get("exomem.io/catalogue-build-outcome"),
        catalogue_build_cancelled=annotations.get("exomem.io/catalogue-build-cancelled"),
        statefulset_upgrade_target=annotations.get(UPGRADE_TARGET_ANNOTATION),
        statefulset_upgrade_phase=annotations.get(UPGRADE_PHASE_ANNOTATION),
        statefulset_store_migration=annotations.get(STORE_MIGRATION_ANNOTATION),
        statefulset_store_restore_point=annotations.get(STORE_RESTORE_POINT_ANNOTATION),
        statefulset_store_move=STORE_MOVE_ANNOTATION in annotations,
        statefulset_store_served=STORE_SERVED_ANNOTATION in annotations,
        statefulset_upgrade_window=annotations.get(UPGRADE_WINDOW_ANNOTATION),
        statefulset_upgrade_window_at=annotations.get(UPGRADE_WINDOW_AT_ANNOTATION),
        statefulset_candidate_since=_parse_timestamp(annotations.get(CANDIDATE_SINCE_ANNOTATION)),
        # As ClusterClient.observe() reads managedFields: the hold keys the fake's patch owns.
        statefulset_patched_hold=frozenset(cluster.patch_owned.get(namespace_name(cell_id), ()))
        & UPGRADE_START_ANNOTATION_KEYS,
        pod_exists=running,
        pod_uses_volume=running,
        pod_ready=running,
        pod_init_completed=running,
        ready_pod_image=image if running else None,
        target_pod_ip="10.42.0.9" if running else None,
        target_pod_restarts=0 if running else None,
    )
    fields.update(overrides)
    return ClusterObservation(**fields)


def _liveness_timing(statefulset: dict) -> dict[str, int]:
    probe = statefulset["spec"]["template"]["spec"]["containers"][0]["livenessProbe"]
    return {key: probe[key] for key in LIVENESS_TIMING}


# A timing that an earlier cellctl rendered: the live object of a cell that has not restarted since.
EARLIER_LIVENESS_TIMING = {"periodSeconds": 10, "timeoutSeconds": 2, "failureThreshold": 3}


def _render_earlier_liveness(cluster: FakeClusterGateway, cell_id: str) -> dict:
    """Put the earlier timing on the applied StatefulSet and return a copy of its pod template."""
    template = cluster.applied[(namespace_name(cell_id), "StatefulSet", "cell")]["spec"]["template"]
    template["spec"]["containers"][0]["livenessProbe"].update(EARLIER_LIVENESS_TIMING)
    return deepcopy(template)


async def _converge(connection, cluster: FakeClusterGateway, cell_id: str, now: datetime) -> None:
    for _ in range(2):
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(), now=now
        )
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
    await reconcile.reconcile_once(
        connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(), now=now
    )


async def test_an_env_flip_is_recorded_only_by_the_pass_after_it_was_applied(cell_db: CellDatabase) -> None:
    # M4: the pass that applies READ_ONLY must not also record convergence
    # from the pod it saw before the apply.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge(connection, cluster, cell_id, now)
        row = (await db.select_all_rows(connection))[0]
        assert (row.observed_state, row.ready, row.observed_generation) == ("running", True, 1)

        owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
        try:
            await owner.execute("UPDATE exomem_cloud_cells SET desired_state = 'read_only' WHERE cell_id = $1", cell_id)
        finally:
            await owner.close()
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(), now=now
        )
        env = cluster.applied[(namespace_name(cell_id), "StatefulSet", "cell")]["spec"]["template"]["spec"]["containers"][0]["env"]
        assert {"name": "EXOMEM_CLOUD_READ_ONLY", "value": "1"} in env
        row = (await db.select_all_rows(connection))[0]
        assert row.observed_generation == 1 and row.ready is False

        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(), now=now
        )
        row = (await db.select_all_rows(connection))[0]
        assert (row.observed_state, row.ready, row.observed_generation) == ("read_only", True, 2)
    finally:
        await connection.close()


async def test_a_notification_during_a_pass_triggers_the_next_pass(cell_db: CellDatabase, monkeypatch) -> None:
    # D4: a pending notification is cleared before a pass starts, never
    # after it, so one that arrives during a pass triggers the next one.
    real_pass = reconcile.reconcile_once
    passes: list[float] = []

    async def pass_that_is_notified_midway(connection, *args, **kwargs):
        passes.append(time.monotonic())
        await real_pass(connection, *args, **kwargs)
        if len(passes) == 1:
            owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
            try:
                await owner.execute("SELECT pg_notify($1, 'mid-pass')", db.NOTIFY_CHANNEL)
            finally:
                await owner.close()
            await asyncio.sleep(0.3)  # the notification lands while this pass is still running

    monkeypatch.setattr(reconcile, "reconcile_once", pass_that_is_notified_midway)
    task = asyncio.create_task(
        reconcile.run_loop(
            cell_db.dsn(role="exomem_cellctl"), FakeClusterGateway(), FakeHetznerVolumeProvider(),
            _secrets_config(), _cluster_config(),
        )
    )
    try:
        deadline = time.monotonic() + 2.0  # well inside the poll interval
        while time.monotonic() < deadline and len(passes) < 2:
            await asyncio.sleep(0.05)
        assert len(passes) >= 2, "a notification received during a pass was dropped"
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_a_timed_out_pass_reopens_the_database_session(cell_db: CellDatabase, monkeypatch) -> None:
    # The command timeout is what detects a half-open session on the client
    # side; the loop must then reopen it rather than retry on it forever.
    real_connect = db.connect
    connects: list[str] = []
    calls = {"passes": 0}

    async def counting_connect(dsn: str):
        connects.append(dsn)
        return await real_connect(dsn)

    async def pass_that_times_out_once(connection, *args, **kwargs):
        calls["passes"] += 1
        if calls["passes"] == 1:
            raise TimeoutError

    monkeypatch.setattr(db, "connect", counting_connect)
    monkeypatch.setattr(reconcile, "reconcile_once", pass_that_times_out_once)
    task = asyncio.create_task(
        reconcile.run_loop(
            cell_db.dsn(role="exomem_cellctl"), FakeClusterGateway(), FakeHetznerVolumeProvider(),
            _secrets_config(), _cluster_config(),
        )
    )
    try:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(connects) < 2:
            await asyncio.sleep(0.05)
        assert len(connects) >= 2
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_a_session_lost_inside_a_row_aborts_the_pass_so_the_loop_reconnects(cell_db: CellDatabase) -> None:
    # The per-row boundary isolates one row's failure, but a lost session is
    # every row's failure: it must reach run_loop's reconnect, not be logged
    # once per row against a dead connection.
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))

    class _PartitionedGateway(FakeClusterGateway):
        def apply_all(self, manifests: list[dict]) -> None:
            connection.terminate()
            super().apply_all(manifests)

    with pytest.raises(asyncpg.InterfaceError):
        await reconcile.reconcile_once(
            connection, _PartitionedGateway(), FakeHetznerVolumeProvider(), _secrets_config(),
            _cluster_config(), now=datetime(2026, 1, 1, 12, tzinfo=UTC),
        )


# --- D4 digest gating: one in-flight re-apply at a time ---------------------

_NOW_DIGEST = datetime(2026, 1, 1, 12, tzinfo=UTC)


def _clean_row(cell_id: str, **overrides: object) -> CellRow:
    defaults: dict[str, object] = dict(
        cell_id=cell_id,
        tenant_id=tenant_uuid(f"tenant-{cell_id[0]}"),
        storage_gib=10,
        rollout_priority=1,
        desired_state="running",
        desired_image=None,
        generation=1,
        observed_generation=1,
        observed_state="running",
        ready=True,
    )
    defaults.update(overrides)
    return CellRow(**defaults)


def _select(rows, observations, digests, now=_NOW_DIGEST):
    return reconcile._select_render_digest_candidate(rows, observations, digests, now, reconcile.DEFAULT_RECONCILE_CONFIG)


def test_a_cell_not_ready_for_another_reason_never_blocks_the_digest_rollout() -> None:
    a, b, broken = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb", "cccccccccccccccc"
    rows = [_clean_row(a), _clean_row(b), _clean_row(broken, observed_state="failed", ready=False)]
    observations = {
        a: _served(a, statefulset_render_digest="old"),
        b: _served(b, statefulset_render_digest="old"),
        broken: _served(broken, statefulset_render_digest="old", pod_ready=False),
    }
    assert _select(rows, observations, {a: "new", b: "new", broken: "new"}) == a


def test_only_a_cell_in_flight_on_the_current_digest_holds_the_next_one_back() -> None:
    a, b = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    rows = [_clean_row(a, observed_state="provisioning", ready=False), _clean_row(b)]
    digests = {a: "new", b: "new"}

    def observations(applied_at):
        return {
            a: _served(a, statefulset_render_digest="new", statefulset_render_digest_applied_at=applied_at, pod_ready=False),
            b: _served(b, statefulset_render_digest="old"),
        }

    assert _select(rows, observations(_NOW_DIGEST - timedelta(minutes=2)), digests) is None
    # Re-applied more than 10 minutes ago and still not Ready: no longer in flight.
    assert _select(rows, observations(_NOW_DIGEST - timedelta(minutes=11)), digests) == b


def test_a_row_whose_statefulset_was_refused_is_never_a_digest_candidate() -> None:
    a, b = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    rows = [_clean_row(a, last_error_code="MANIFEST_IMMUTABLE"), _clean_row(b)]
    observations = {a: _served(a, statefulset_render_digest="old"), b: _served(b, statefulset_render_digest="old")}
    digests = {a: "new", b: "new"}
    config = reconcile.DEFAULT_RECONCILE_CONFIG
    parked = frozenset({a})
    assert reconcile._select_render_digest_candidate(rows, observations, digests, _NOW_DIGEST, config, parked, parked) == b
    # Parked for another object only: its rotation is not held back.
    assert reconcile._select_render_digest_candidate(rows, observations, digests, _NOW_DIGEST, config, parked) == a


def _rotated_secrets() -> reconcile.SecretsConfig:
    return reconcile.SecretsConfig(
        cell_token_key_current=b"n" * 32,
        cell_token_key_previous=b"c" * 32,
        cell_token_key_version=2,
        cell_token_key_previous_version=1,
        backup_master_keys={1: b"m" * 32},
        backup_master_key_current_version=1,
    )


async def test_a_bearer_rotation_reaches_every_healthy_cell_past_a_broken_one(cell_db: CellDatabase) -> None:
    # NEW5: one broken serving cell must not stall a fleet-wide rotation, and
    # the healthy cells still restart one at a time.
    from cellctl.manifests import RENDER_DIGEST_APPLIED_AT_ANNOTATION

    a, b, broken = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb", "cccccccccccccccc"
    for cell_id in (a, b, broken):
        await _seed_cell(cell_db, cell_id, f"tenant-{cell_id[0]}")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = _NOW_DIGEST

    async def run(secrets: reconcile.SecretsConfig) -> None:
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), secrets, _cluster_config(), now=now
        )

    def rotated(cell_id: str) -> bool:
        return "cell-token-previous" in cluster.applied[(namespace_name(cell_id), "Secret", "cell-credentials")]["data"]

    try:
        for _ in range(3):
            await run(_secrets_config())
            for cell_id in (a, b, broken):
                cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        # The broken cell's pod crash-loops for a reason of its own.
        cluster.observations[broken] = _observed_from_applied(cluster, broken, pod_ready=False, ready_pod_image=None)

        await run(_rotated_secrets())
        assert (rotated(a), rotated(b)) == (True, False)
        statefulset = cluster.applied[(namespace_name(a), "StatefulSet", "cell")]
        assert statefulset["metadata"]["annotations"][RENDER_DIGEST_APPLIED_AT_ANNOTATION] == now.isoformat()

        # A restarts on the new template: in flight, so B waits.
        cluster.observations[a] = _observed_from_applied(cluster, a, pod_ready=False, ready_pod_image=None)
        now += timedelta(seconds=5)
        await run(_rotated_secrets())
        assert rotated(b) is False
        # A routine re-apply of A carries the applied-at forward.
        statefulset = cluster.applied[(namespace_name(a), "StatefulSet", "cell")]
        assert statefulset["metadata"]["annotations"][RENDER_DIGEST_APPLIED_AT_ANNOTATION] == _NOW_DIGEST.isoformat()

        # A is Ready again: B goes next, although the broken cell is still down.
        cluster.observations[a] = _observed_from_applied(cluster, a)
        now += timedelta(seconds=5)
        await run(_rotated_secrets())
        assert rotated(b) is True
    finally:
        await connection.close()


async def test_import_registration_reapplies_the_selected_serving_cell_only(cell_db: CellDatabase) -> None:
    from cellctl.manifests import IMPORT_REGISTRATION_LABEL, RENDER_DIGEST_ANNOTATION

    selected, ordinary = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    for cell_id in (selected, ordinary):
        await _seed_cell(cell_db, cell_id, f"tenant-{cell_id[0]}")
    cluster = FakeClusterGateway()
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    url = "https://exomem-protected-executor.exomem-protected-executor.svc:8770/internal/v1/import-recipient/register"
    configuration = dataclasses.replace(
        _cluster_config(), enforce_pod_templates=True, import_registration_url=url,
        protected_executor_namespace="exomem-protected-executor",
    )
    now = _NOW_DIGEST

    async def reconcile_cells() -> None:
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), configuration, now=now
        )

    def serving(cell_id: str) -> dict:
        return cluster.applied[(namespace_name(cell_id), "StatefulSet", "cell")]

    try:
        for _ in range(3):
            await reconcile_cells()
            for cell_id in (selected, ordinary):
                cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        previous = {cell_id: serving(cell_id)["metadata"]["annotations"][RENDER_DIGEST_ANNOTATION]
                    for cell_id in (selected, ordinary)}
        cluster.observations[selected] = _observed_from_applied(cluster, selected, namespace_import_registration=True)
        now += timedelta(seconds=5)
        await reconcile_cells()

        assert serving(selected)["metadata"]["annotations"][RENDER_DIGEST_ANNOTATION] != previous[selected]
        pod = serving(selected)["spec"]["template"]["spec"]
        registration = next(e["value"] for e in pod["containers"][0]["env"]
                            if e["name"] == "EXOMEM_CLOUD_IMPORT_REGISTRATION_URL")
        assert registration == url
        route = cluster.applied[(namespace_name(selected), "NetworkPolicy", "import-registration")]
        executor_peer = route["spec"]["egress"][0]["to"][0]
        assert executor_peer["namespaceSelector"]["matchLabels"] == {
            "kubernetes.io/metadata.name": "exomem-protected-executor",
        }
        assert IMPORT_REGISTRATION_LABEL not in cluster.applied[("", "Namespace", namespace_name(selected))]["metadata"]["labels"]
        assert serving(ordinary)["metadata"]["annotations"][RENDER_DIGEST_ANNOTATION] == previous[ordinary]
        assert (namespace_name(ordinary), "NetworkPolicy", "import-registration") not in cluster.applied

        cluster.observations[selected] = _observed_from_applied(cluster, selected)
        now += timedelta(seconds=5)
        await reconcile_cells()
        template = serving(selected)["spec"]["template"]
        assert IMPORT_REGISTRATION_LABEL not in template["metadata"]["labels"]
        assert route["spec"]["podSelector"]["matchLabels"][IMPORT_REGISTRATION_LABEL] == "true"
    finally:
        await connection.close()


# --- D4 refusals ---------------------------------------------------------------

from kubernetes.client.rest import ApiException  # noqa: E402

_ATTEMPT_SNAPSHOT = "e" * 64


class _RefusingGateway(FakeClusterGateway):
    """Answers the StatefulSet apply for `cell_id` with `status` while armed."""

    def __init__(self, cell_id: str, status: int, *, only_image: str | None = None, times: int | None = None) -> None:
        super().__init__()
        self.cell_id = cell_id
        self.status = status
        self.only_image = only_image
        self.times = times
        self.armed = False
        self.attempts = 0

    def apply_all(self, manifests: list[dict]) -> None:
        for manifest in manifests:
            if (
                self.armed
                and manifest["kind"] == "StatefulSet"
                and manifest["metadata"]["namespace"] == namespace_name(self.cell_id)
                and (self.only_image is None or manifest["spec"]["template"]["spec"]["containers"][0]["image"] == self.only_image)
            ):
                self.attempts += 1
                if self.times is None or self.attempts <= self.times:
                    raise ApiException(status=self.status, reason="refused by the test")
        super().apply_all(manifests)


async def _pass(connection, cluster, now, secrets=None, memory=None) -> None:
    await reconcile.reconcile_once(
        connection, cluster, FakeHetznerVolumeProvider(), secrets or _secrets_config(), _cluster_config(),
        now=now, memory=memory,
    )


async def test_a_cell_that_a_removal_holds_is_left_as_it_is(cell_db: CellDatabase) -> None:
    """Defect: cellctl starts the cell, backs it up or opens its routes while an operator's run changes its volume."""
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        assert await db.cells_under_removal(connection) == frozenset()
        await _converge(connection, cluster, cell_id, now)
        assert (await db.select_all_rows(connection))[0].ready
        await owner.execute("ALTER TABLE exomem_cloud_cells ADD COLUMN IF NOT EXISTS removal_active boolean "
                            "NOT NULL DEFAULT false")
        await owner.execute("UPDATE exomem_cloud_cells SET removal_active = true, storage_gib = storage_gib + 5")
        cluster.applied.clear()
        cluster.observations[cell_id] = dataclasses.replace(cluster.observations[cell_id], pod_ready=False)
        # Past the time of every backup, and with a new size waiting.
        await _pass(connection, cluster, now + timedelta(days=2))
        assert not cluster.applied and not cluster.jobs
        assert not (await db.select_all_rows(connection))[0].ready, "the gateway must tell the owner to wait"
        await owner.execute("UPDATE exomem_cloud_cells SET removal_active = false")
        await _pass(connection, cluster, now + timedelta(days=2, seconds=5))
        assert cluster.applied, "after the run the cell is cellctl's again"
    finally:
        await owner.close()
        await connection.close()


async def _set_cell_image(cell_db: CellDatabase, image: str) -> None:
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute("INSERT INTO exomem_cloud_settings (key, value) VALUES ('cell_image', to_jsonb($1::text)) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", image)
    finally:
        await owner.close()


async def _drive_to_first_target_apply(connection, cluster, cell_id: str, now: datetime) -> datetime:
    """From a converged cell and a new cell_image: start the hold, run and
    record the attempt's own backup. The next pass applies the target."""

    await _pass(connection, cluster, now)  # hold starts, scaled to 0
    cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
    now += timedelta(seconds=5)
    await _pass(connection, cluster, now)  # backup Job runs
    cluster.observations[cell_id] = _observed_from_applied(
        cluster, cell_id, backup_job_succeeded=True, backup_job_snapshot_id=_ATTEMPT_SNAPSHOT
    )
    now += timedelta(seconds=30)
    await _pass(connection, cluster, now)  # snapshot recorded
    cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
    return now + timedelta(seconds=5)


async def test_a_refused_routine_apply_is_parked_until_its_backoff_or_a_generation_change(cell_db: CellDatabase) -> None:
    # L6: a 422 (an immutable field, a PVC shrink) is a refusal. It sets
    # MANIFEST_IMMUTABLE, records no observed_generation, and is not
    # re-applied every 5 seconds; a generation change unparks it at once.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _RefusingGateway(cell_id, 422)
    cluster.armed = True
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        for step in range(10):
            await _pass(connection, cluster, now + timedelta(seconds=5 * step), memory=memory)
        assert cluster.attempts == 1
        row = (await db.select_all_rows(connection))[0]
        assert (row.last_error_code, row.observed_generation) == ("MANIFEST_IMMUTABLE", None)

        owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
        try:
            await owner.execute("UPDATE exomem_cloud_cells SET desired_state = 'read_only' WHERE cell_id = $1", cell_id)
        finally:
            await owner.close()
        await _pass(connection, cluster, now + timedelta(minutes=1), memory=memory)
        assert cluster.attempts == 2
    finally:
        await connection.close()


async def test_a_throttled_routine_apply_is_transient_and_retried_next_pass(cell_db: CellDatabase) -> None:
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _RefusingGateway(cell_id, 429, times=1)
    cluster.armed = True
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _pass(connection, cluster, now)
        row = (await db.select_all_rows(connection))[0]
        assert row.last_error_code is None
        await _pass(connection, cluster, now + timedelta(seconds=5))
        assert cluster.attempts == 2
        assert (namespace_name(cell_id), "StatefulSet", "cell") in cluster.applied
    finally:
        await connection.close()


async def test_a_throttled_first_target_apply_never_pauses_the_fleet(cell_db: CellDatabase) -> None:
    # D6 step 3 uses the D4 classification: a 429 is transient, retried on
    # the next pass, and never TARGET_REJECTED.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _RefusingGateway(cell_id, 429, only_image=IMAGE_B, times=1)
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge(connection, cluster, cell_id, now - timedelta(minutes=5))
        await _set_cell_image(cell_db, IMAGE_B)
        now = await _drive_to_first_target_apply(connection, cluster, cell_id, now)
        cluster.armed = True
        await _pass(connection, cluster, now)
        rollout = await db.read_rollout(connection)
        row = (await db.select_all_rows(connection))[0]
        assert rollout.paused is False and row.last_error_code != "TARGET_REJECTED" and row.hold_kind == "upgrade"
        await _pass(connection, cluster, now + timedelta(seconds=5))
        statefulset = cluster.applied[(namespace_name(cell_id), "StatefulSet", "cell")]
        assert statefulset["spec"]["template"]["spec"]["containers"][0]["image"] == IMAGE_B
    finally:
        await connection.close()


async def test_a_refused_first_target_apply_ends_the_attempt_as_target_rejected(cell_db: CellDatabase) -> None:
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _RefusingGateway(cell_id, 403, only_image=IMAGE_B)
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge(connection, cluster, cell_id, now - timedelta(minutes=5))
        await _set_cell_image(cell_db, IMAGE_B)
        now = await _drive_to_first_target_apply(connection, cluster, cell_id, now)
        cluster.armed = True
        await _pass(connection, cluster, now)
        rollout = await db.read_rollout(connection)
        row = (await db.select_all_rows(connection))[0]
        assert (rollout.paused, rollout.error_code, row.last_error_code) == (True, "TARGET_REJECTED", "TARGET_REJECTED")
        statefulset = cluster.applied[(namespace_name(cell_id), "StatefulSet", "cell")]
        assert statefulset["spec"]["template"]["spec"]["containers"][0]["image"] == IMAGE_A
        assert statefulset["spec"]["replicas"] == 1
    finally:
        await connection.close()


async def test_a_refused_digest_candidate_does_not_stall_the_rest_of_the_rotation(cell_db: CellDatabase) -> None:
    # NEW6: the refused cell is parked with MANIFEST_IMMUTABLE and is never
    # the digest candidate again, so the next cell rotates.
    a, b = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    for cell_id in (a, b):
        await _seed_cell(cell_db, cell_id, f"tenant-{cell_id[0]}")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _RefusingGateway(a, 422)
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        for _ in range(3):
            await _pass(connection, cluster, now, memory=memory)
            for cell_id in (a, b):
                cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        cluster.armed = True
        for step in range(4):
            await _pass(
                connection, cluster, now + timedelta(seconds=5 * (step + 1)), secrets=_rotated_secrets(), memory=memory
            )
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        assert rows[a].last_error_code == "MANIFEST_IMMUTABLE"
        assert cluster.attempts == 1
        assert "cell-token-previous" in cluster.applied[(namespace_name(b), "Secret", "cell-credentials")]["data"]
    finally:
        await connection.close()


def test_a_refused_row_starts_no_upgrade_but_is_backed_up_unless_its_statefulset_was_refused() -> None:
    from cellctl.rollout import select_upgrade_candidates

    owner, parked, tenant = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb", "cccccccccccccccc"
    rows = [
        _clean_row(owner, rollout_priority=0, observed_image=IMAGE_B),
        _clean_row(parked, last_error_code="MANIFEST_IMMUTABLE", observed_image=IMAGE_A),
        _clean_row(tenant, rollout_priority=2, observed_image=IMAGE_A),
    ]
    observations = {
        owner: _served(owner, statefulset_image=IMAGE_B),
        parked: _served(parked),
        tenant: _served(tenant),
    }
    now = datetime(2026, 1, 1, 3, tzinfo=UTC)
    pick = select_upgrade_candidates(
        rows, observations, RolloutRow(), IMAGE_B, now=now, restore_active=False, concurrency_per_node=1, refused=frozenset({parked})
    )
    assert pick == {tenant}
    config = dataclasses.replace(reconcile.DEFAULT_RECONCILE_CONFIG, backup_concurrency=3)
    assert parked in reconcile._select_backup_candidates(rows, observations, now, config)
    assert parked not in reconcile._select_backup_candidates(rows, observations, now, config, frozenset({parked}))


@pytest.mark.parametrize(("code", "snapshot"), [
    ("BACKUP_SOURCE_NOT_A_VAULT", None),
    ("BACKUP_PRUNE_FAILED", "a" * 64),
])
async def test_a_failed_backup_logs_its_code_and_keeps_any_restore_point(cell_db: CellDatabase, caplog, code, snapshot) -> None:
    # A failed prune already stored a snapshot. Reconcile records it before deleting the Job
    # but leaves backup freshness unchanged, so repeated failures still alert.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    window = datetime(2026, 1, 1, 2, tzinfo=UTC)
    try:
        for _ in range(3):
            await _pass(connection, cluster, window - timedelta(hours=3))
            cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        await _pass(connection, cluster, window)
        assert (await db.select_all_rows(connection))[0].hold_kind == "backup"
        cluster.observations[cell_id] = _observed_from_applied(
            cluster, cell_id, pod_exists=False, pod_uses_volume=False, pod_ready=False,
            backup_job_failed=True, backup_job_failure_code=code, backup_job_snapshot_id=snapshot,
        )

        with caplog.at_level(logging.WARNING, logger="cellctl"):
            await _pass(connection, cluster, window + timedelta(minutes=1))

        finished = (await db.select_all_rows(connection))[0]
        assert finished.last_error_code == "BACKUP_FAILED"
        assert finished.last_backup_snapshot == snapshot
        assert finished.last_backup_at is None
        assert f"cell {cell_id}'s backup failed: {code}" in caplog.text
        assert snapshot is None or snapshot not in caplog.text
    finally:
        await connection.close()


async def test_a_pod_stuck_terminating_cannot_hold_the_only_backup_slot_all_night(cell_db: CellDatabase) -> None:
    # NEW7 / D8 "Bounded": the backup deadline runs from hold-started-at, so
    # it also bounds the wait for the volume; the failed hold deletes its
    # Job before the cell restarts, and the other due cell gets the slot.
    from cellctl.manifests import BACKUP_JOB_NAME, hold_job_name

    a, b = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    for cell_id in (a, b):
        await _seed_cell(cell_db, cell_id, f"tenant-{cell_id[0]}")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    window = datetime(2026, 1, 1, 2, tzinfo=UTC)
    try:
        for _ in range(3):
            await _pass(connection, cluster, window - timedelta(hours=3))
            for cell_id in (a, b):
                cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        await _pass(connection, cluster, window)
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        held = next(cell_id for cell_id, row in rows.items() if row.hold_kind == "backup")
        other = b if held == a else a
        # The held cell's old pod never finishes terminating (a CSI unmount hang).
        cluster.observations[held] = _observed_from_applied(
            cluster, held, pod_exists=True, pod_terminating=True, pod_uses_volume=True, pod_ready=False
        )
        cluster.events.clear()
        for minutes in (5, 10, 16):
            await _pass(connection, cluster, window + timedelta(minutes=minutes))
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        assert rows[held].hold_kind is None and rows[held].last_error_code == "BACKUP_FAILED"
        job = hold_job_name(BACKUP_JOB_NAME, window.isoformat())
        held_events = [event for event in cluster.events if event[1] == namespace_name(held)]
        assert held_events[-2:] == [("delete_job", namespace_name(held), job), ("apply_statefulset", namespace_name(held), 1)]

        cluster.observations[held] = _observed_from_applied(cluster, held)
        await _pass(connection, cluster, window + timedelta(minutes=17))
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        assert rows[other].hold_kind == "backup"
    finally:
        await connection.close()


# --- D4 per-object refusals ----------------------------------------------------


class _ObjectRefusingGateway(FakeClusterGateway):
    """Applies each manifest in order, as ClusterClient does, answering any
    manifest `refuse(manifest)` names a status for with that ApiException."""

    def __init__(self, refuse=None) -> None:
        super().__init__()
        self.refuse = refuse
        self.refused: list[tuple[str, str]] = []

    def apply_all(self, manifests: list[dict]) -> None:
        for manifest in manifests:
            status = self.refuse(manifest) if self.refuse else None
            if status:
                self.refused.append((manifest["kind"], manifest["metadata"]["name"]))
                raise ApiException(status=status, reason="refused by the test")
            super().apply_all([manifest])


def _statefulset(cluster: FakeClusterGateway, cell_id: str) -> dict:
    return cluster.applied[(namespace_name(cell_id), "StatefulSet", "cell")]


def _refuse_kind(cell_id: str, kind: str, status: int = 422, *, name: str | None = None):
    def refuse(manifest: dict) -> int | None:
        metadata = manifest["metadata"]
        in_cell = metadata.get("namespace", metadata["name"]) == namespace_name(cell_id)
        if in_cell and manifest["kind"] == kind and (name is None or metadata["name"] == name):
            return status
        return None

    return refuse


async def _set_storage(cell_db: CellDatabase, cell_id: str, gib: int, *, desired_state: str | None = None) -> None:
    # storage_gib is not a generation column; a desired_state change alongside
    # it makes the next pass a routine apply that meets the PVC refusal.
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute(
            "UPDATE exomem_cloud_cells SET storage_gib = $2, desired_state = coalesce($3, desired_state) WHERE cell_id = $1",
            cell_id,
            gib,
            desired_state,
        )
    finally:
        await owner.close()


async def _converge_all(connection, cluster, cell_ids, now, memory) -> None:
    for _ in range(3):
        await _pass(connection, cluster, now, memory=memory)
        for cell_id in cell_ids:
            cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)


async def test_a_refused_pvc_inside_a_backup_hold_does_not_stop_the_hold_exiting_on_its_bound(cell_db: CellDatabase) -> None:
    # HIGH-1 (N1): a plan downgrade mid-hold makes every apply refuse the PVC
    # shrink. The StatefulSet still gets its own attempt, so the hold exits
    # on its deadline and the tenant is back at its desired replicas, while
    # the PVC refusal stays recorded.
    from cellctl.manifests import HOLD_ANNOTATION

    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ObjectRefusingGateway()
    memory = reconcile.LoopMemory()
    window = datetime(2026, 1, 1, 2, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [cell_id], window - timedelta(hours=3), memory)
        await _pass(connection, cluster, window, memory=memory)
        assert _statefulset(cluster, cell_id)["metadata"]["annotations"].get(HOLD_ANNOTATION) == "backup"

        await _set_storage(cell_db, cell_id, 5)
        cluster.refuse = _refuse_kind(cell_id, "PersistentVolumeClaim")
        for minute in range(1, 61):
            cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
            await _pass(connection, cluster, window + timedelta(minutes=minute), memory=memory)

        statefulset = _statefulset(cluster, cell_id)
        assert (statefulset["spec"]["replicas"], statefulset["metadata"]["annotations"].get(HOLD_ANNOTATION)) == (1, None)
        row = (await db.select_all_rows(connection))[0]
        assert (row.hold_kind, row.last_error_code, row.observed_generation) == (None, "MANIFEST_IMMUTABLE", 1)
        pvc = cluster.applied[(namespace_name(cell_id), "PersistentVolumeClaim", "cell-data")]
        assert pvc["spec"]["resources"]["requests"]["storage"] == "10Gi"
    finally:
        await connection.close()


async def test_a_rotation_start_with_its_secret_refused_leaves_the_running_template_untouched(cell_db: CellDatabase) -> None:
    # R1: the rotated template references cell-token-previous, which only
    # the refused Secret carries. Outside a hold the StatefulSet is held
    # back, so the healthy pod keeps running; the other objects still apply.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ObjectRefusingGateway()
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [cell_id], now, memory)
        before = _statefulset(cluster, cell_id)
        cluster.applied.pop((namespace_name(cell_id), "Service", "cell"))
        cluster.refuse = _refuse_kind(cell_id, "Secret")
        await _pass(connection, cluster, now + timedelta(seconds=5), secrets=_rotated_secrets(), memory=memory)

        assert _statefulset(cluster, cell_id) is before
        assert (namespace_name(cell_id), "Service", "cell") in cluster.applied
        row = (await db.select_all_rows(connection))[0]
        assert row.last_error_code == "MANIFEST_IMMUTABLE"
    finally:
        await connection.close()


async def test_a_new_cell_whose_network_policy_is_refused_gets_no_statefulset(cell_db: CellDatabase) -> None:
    # R1: a StatefulSet that does not exist yet is created only when every
    # earlier object applied, so a new cell never starts unisolated.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ObjectRefusingGateway(_refuse_kind(cell_id, "NetworkPolicy", name="runtime-ingress"))
    try:
        await _pass(connection, cluster, datetime(2026, 1, 1, 12, tzinfo=UTC), memory=reconcile.LoopMemory())
        assert (namespace_name(cell_id), "StatefulSet", "cell") not in cluster.applied
        assert (namespace_name(cell_id), "NetworkPolicy", "default-deny") in cluster.applied
        row = (await db.select_all_rows(connection))[0]
        assert row.last_error_code == "MANIFEST_IMMUTABLE"
    finally:
        await connection.close()


async def test_a_pvc_only_refusal_on_a_running_cell_still_lets_a_rotation_reach_it(cell_db: CellDatabase) -> None:
    # R1 is narrow: a refused PVC never gates the StatefulSet outside a hold,
    # or a permanent plan-downgrade refusal would block rotation forever.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ObjectRefusingGateway()
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [cell_id], now, memory)
        await _set_storage(cell_db, cell_id, 5, desired_state="read_only")
        cluster.refuse = _refuse_kind(cell_id, "PersistentVolumeClaim")
        await _pass(connection, cluster, now + timedelta(seconds=5), memory=memory)
        assert cluster.refused == [("PersistentVolumeClaim", "cell-data")]
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        await _pass(connection, cluster, now + timedelta(seconds=10), secrets=_rotated_secrets(), memory=memory)

        env = _statefulset(cluster, cell_id)["spec"]["template"]["spec"]["containers"][0]["env"]
        assert any(entry["name"] == "EXOMEM_CLOUD_CELL_TOKEN_PREVIOUS" for entry in env)
        assert "cell-token-previous" in cluster.applied[(namespace_name(cell_id), "Secret", "cell-credentials")]["data"]
    finally:
        await connection.close()


# --- D4 refusal parking: keyed on (generation, digest, image), with backoff ----


async def _set_desired_state(cell_db: CellDatabase, cell_id: str, desired_state: str) -> None:
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute("UPDATE exomem_cloud_cells SET desired_state = $2 WHERE cell_id = $1", cell_id, desired_state)
    finally:
        await owner.close()


async def test_a_new_cell_refused_for_a_bad_cell_image_provisions_once_the_setting_is_fixed(cell_db: CellDatabase) -> None:
    # N2: the image to render is part of the park key, so fixing the
    # cell_image setting unparks the row on the very next pass. Until then
    # the refused row is not re-applied at loop speed.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    await _set_cell_image(cell_db, "registry.example/cell:latest")  # an operator slip: a tag, not a digest
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))

    def image_pin(manifest: dict) -> int | None:
        if manifest["kind"] != "StatefulSet":
            return None
        return None if "@sha256:" in manifest["spec"]["template"]["spec"]["containers"][0]["image"] else 403

    cluster = _ObjectRefusingGateway(image_pin)
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        for step in range(6):
            await _pass(connection, cluster, now + timedelta(seconds=5 * step), memory=memory)
        assert cluster.refused == [("StatefulSet", "cell")]
        row = (await db.select_all_rows(connection))[0]
        assert (row.last_error_code, row.observed_generation) == ("MANIFEST_IMMUTABLE", None)

        await _set_cell_image(cell_db, IMAGE_A)
        await _pass(connection, cluster, now + timedelta(seconds=35), memory=memory)
        assert _statefulset(cluster, cell_id)["spec"]["template"]["spec"]["containers"][0]["image"] == IMAGE_A
        assert (await db.select_all_rows(connection))[0].observed_state == "provisioning"
    finally:
        await connection.close()


async def test_one_refused_apply_on_a_running_cell_does_not_stop_its_backup_or_rotation(cell_db: CellDatabase) -> None:
    # N3: a permanent PVC refusal (a plan downgrade) parks the row, but the
    # night's backup still runs and a bearer rotation still reaches it, and
    # the refused object is retried on the backoff, never at loop speed.
    from cellctl.manifests import HOLD_ANNOTATION

    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ObjectRefusingGateway()
    memory = reconcile.LoopMemory()
    window = datetime(2026, 1, 2, 2, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [cell_id], window - timedelta(days=1, hours=3), memory)
        await _set_storage(cell_db, cell_id, 5, desired_state="read_only")
        cluster.refuse = _refuse_kind(cell_id, "PersistentVolumeClaim")
        await _pass(connection, cluster, window - timedelta(days=1), memory=memory)
        assert cluster.refused == [("PersistentVolumeClaim", "cell-data")]
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        await _pass(connection, cluster, window - timedelta(days=1) + timedelta(seconds=5), memory=memory)
        for minute in range(0, 180, 5):
            if _statefulset(cluster, cell_id)["metadata"]["annotations"].get(HOLD_ANNOTATION) == "backup":
                cluster.observations[cell_id] = _observed_from_applied(
                    cluster, cell_id, backup_job_succeeded=True, backup_job_snapshot_id=_ATTEMPT_SNAPSHOT
                )
            else:
                cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
            await _pass(connection, cluster, window + timedelta(minutes=minute), secrets=_rotated_secrets(), memory=memory)

        row = (await db.select_all_rows(connection))[0]
        assert row.last_backup_snapshot == _ATTEMPT_SNAPSHOT
        assert "cell-token-previous" in cluster.applied[(namespace_name(cell_id), "Secret", "cell-credentials")]["data"]
        assert row.last_error_code == "MANIFEST_IMMUTABLE"
        assert len(cluster.refused) <= 15, len(cluster.refused)  # 37 passes; the backoff retries only a handful
    finally:
        await connection.close()


async def test_a_transient_refusal_clears_after_the_backoff_with_no_key_change(cell_db: CellDatabase) -> None:
    # A deploy-skew 403 heals itself: the row is parked for the 2-minute
    # backoff, retried once it passes, and success clears the refusal.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _RefusingGateway(cell_id, 403, times=1)
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [cell_id], now, memory)
        await _set_desired_state(cell_db, cell_id, "read_only")
        cluster.armed = True
        for step in range(24):  # the two minutes of the backoff, one pass every 5 s
            await _pass(connection, cluster, now + timedelta(seconds=5 * step), memory=memory)
        assert cluster.attempts == 1
        await _pass(connection, cluster, now + timedelta(minutes=2), memory=memory)
        assert cluster.attempts == 2
        env = _statefulset(cluster, cell_id)["spec"]["template"]["spec"]["containers"][0]["env"]
        assert {"name": "EXOMEM_CLOUD_READ_ONLY", "value": "1"} in env
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        await _pass(connection, cluster, now + timedelta(minutes=2, seconds=5), memory=memory)
        row = (await db.select_all_rows(connection))[0]
        assert (row.observed_state, row.last_error_code, row.observed_generation) == ("read_only", None, 2)
    finally:
        await connection.close()


async def test_the_refusal_backoff_doubles_from_two_minutes_caps_at_an_hour_and_resets_on_restart(
    cell_db: CellDatabase,
) -> None:
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _RefusingGateway(cell_id, 422)
    memory = reconcile.LoopMemory()
    start = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [cell_id], start - timedelta(minutes=1), memory)
        await _set_desired_state(cell_db, cell_id, "read_only")
        cluster.armed = True
        attempts_at: list[timedelta] = []
        for step in range(0, 4 * 60 * 2):  # four hours, one pass every 30 s
            at = timedelta(seconds=30 * step)
            before = cluster.attempts
            await _pass(connection, cluster, start + at, memory=memory)
            if cluster.attempts > before:
                attempts_at.append(at)
        gaps = [int((later - earlier).total_seconds() // 60) for earlier, later in zip(attempts_at, attempts_at[1:], strict=False)]
        assert gaps[:7] == [2, 4, 8, 16, 32, 60, 60], gaps

        # A restarted cellctl has no memory: it retries each refused row
        # once, then parks it again.
        restarted = reconcile.LoopMemory()
        before = cluster.attempts
        for step in range(3):
            await _pass(connection, cluster, start + timedelta(hours=5, seconds=5 * step), memory=restarted)
        assert cluster.attempts == before + 1
    finally:
        await connection.close()


async def test_a_parked_canary_holds_the_rollout_visibly_and_clears_once_it_unparks(cell_db: CellDatabase) -> None:
    owner, tenant = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    await _seed_cell(cell_db, owner, "tenant-a")
    await _seed_cell(cell_db, tenant, "tenant-b")
    admin = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await admin.execute("UPDATE exomem_cloud_cells SET rollout_priority = 0 WHERE cell_id = $1", owner)
    finally:
        await admin.close()
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ObjectRefusingGateway()
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [owner, tenant], now, memory)
        await _set_storage(cell_db, owner, 5, desired_state="read_only")
        cluster.refuse = _refuse_kind(owner, "PersistentVolumeClaim")
        await _pass(connection, cluster, now + timedelta(seconds=5), memory=memory)
        cluster.observations[owner] = _observed_from_applied(cluster, owner)
        await _pass(connection, cluster, now + timedelta(seconds=6), memory=memory)  # observed Ready, still parked
        await _set_cell_image(cell_db, IMAGE_B)
        await _pass(connection, cluster, now + timedelta(seconds=10), memory=memory)
        rollout = await db.read_rollout(connection)
        assert (rollout.paused, rollout.error_code, rollout.held_cell_id) == (False, "CANARY_PARKED", owner)
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        assert rows[owner].hold_kind is None and rows[tenant].hold_kind is None

        await _set_storage(cell_db, owner, 10, desired_state="running")  # undone: a new generation, a new key
        cluster.refuse = None
        await _pass(connection, cluster, now + timedelta(seconds=15), memory=memory)
        cluster.observations[owner] = _observed_from_applied(cluster, owner)
        await _pass(connection, cluster, now + timedelta(seconds=20), memory=memory)
        await _pass(connection, cluster, now + timedelta(seconds=25), memory=memory)
        rollout = await db.read_rollout(connection)
        assert (rollout.error_code, rollout.held_cell_id) == (None, None)
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        assert rows[owner].hold_kind == "upgrade"
    finally:
        await connection.close()


async def test_an_unqualified_image_leaves_the_canary_serving_until_publication(cell_db: CellDatabase) -> None:
    cell = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell, "tenant-a")

    class QualificationGateway(FakeClusterGateway):
        qualified = frozenset({IMAGE_A})
        reads = 0

        def qualified_cell_images(self) -> frozenset[str]:
            self.reads += 1
            return self.qualified

    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = QualificationGateway()
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    config = dataclasses.replace(_cluster_config(), require_qualified_images=True)
    try:
        await _converge_all(connection, cluster, [cell], now, memory)
        await _set_cell_image(cell_db, IMAGE_B)
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), config,
            now=now + timedelta(seconds=5), memory=memory,
        )
        assert cluster.reads == 1
        rollout = await db.read_rollout(connection)
        assert (rollout.error_code, rollout.held_cell_id) == ("CANARY_IMAGE_UNQUALIFIED", cell)
        row = await db.select_row(connection, cell)
        assert row.hold_kind is None and row.observed_image == IMAGE_A and row.ready
        live = _observed_from_applied(cluster, cell)
        assert live.statefulset_replicas == 1 and live.statefulset_image == IMAGE_A

        cluster.qualified |= {IMAGE_B}
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), config,
            now=now + timedelta(seconds=10), memory=memory,
        )
        assert cluster.reads == 2
        rollout = await db.read_rollout(connection)
        assert (rollout.error_code, rollout.held_cell_id) == (None, None)
        assert (await db.select_row(connection, cell)).hold_kind == "upgrade"
    finally:
        await connection.close()


# --- D4 orphans ----------------------------------------------------------------


class _OrphanGateway(FakeClusterGateway):
    def __init__(self, labelled: dict[str, str]) -> None:
        super().__init__()
        self.labelled = labelled
        self.namespace_lists = 0

    def list_cell_namespaces(self) -> dict[str, str]:
        self.namespace_lists += 1
        return self.labelled


async def test_orphan_namespaces_are_logged_by_cell_id_at_most_every_ten_minutes_and_never_deleted(
    cell_db: CellDatabase, caplog
) -> None:
    import logging

    known, orphan = "aaaaaaaaaaaaaaaa", "zzzzzzzzzzzzzzzz"
    await _seed_cell(cell_db, known, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _OrphanGateway({namespace_name(known): known, namespace_name(orphan): orphan})
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)

    async def run(at: datetime) -> None:
        await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(),
            now=at, memory=memory,
        )

    try:
        with caplog.at_level(logging.WARNING, logger="cellctl"):
            await run(now)
        orphan_logs = [record.getMessage() for record in caplog.records if orphan in record.getMessage()]
        assert len(orphan_logs) == 1
        assert not any(known in record.getMessage() for record in caplog.records if "orphan" in record.getMessage())
        assert cluster.deleted_namespaces == set()

        await run(now + timedelta(minutes=9))
        assert cluster.namespace_lists == 1
        await run(now + timedelta(minutes=10))
        assert cluster.namespace_lists == 2
    finally:
        await connection.close()


async def test_a_canary_stopped_mid_attempt_runs_the_target_before_any_tenant_starts(cell_db: CellDatabase) -> None:
    # NEW1: the owner's row turns stopped after its pre-upgrade backup. The
    # target must still run with 1 replica until Ready, the exit scales it to
    # 0 on the target, and only then may a tenant start its own attempt.
    owner, tenant = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    await _seed_cell(cell_db, owner, "tenant-a")
    await _seed_cell(cell_db, tenant, "tenant-b")
    admin = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)

    def statefulset(cell_id: str) -> dict:
        return cluster.applied[(namespace_name(cell_id), "StatefulSet", "cell")]

    try:
        await admin.execute("UPDATE exomem_cloud_cells SET rollout_priority = 0 WHERE cell_id = $1", owner)
        for _ in range(3):
            await _pass(connection, cluster, now - timedelta(minutes=5))
            for cell_id in (owner, tenant):
                cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        await _set_cell_image(cell_db, IMAGE_B)
        now = await _drive_to_first_target_apply(connection, cluster, owner, now)
        await admin.execute("UPDATE exomem_cloud_cells SET desired_state = 'stopped' WHERE cell_id = $1", owner)

        await _pass(connection, cluster, now)
        assert statefulset(owner)["spec"]["template"]["spec"]["containers"][0]["image"] == IMAGE_B
        assert statefulset(owner)["spec"]["replicas"] == 1
        cluster.observations[owner] = _observed_from_applied(cluster, owner, pod_ready=False, ready_pod_image=None)
        await _pass(connection, cluster, now + timedelta(seconds=5))
        assert statefulset(owner)["spec"]["replicas"] == 1
        assert statefulset(tenant)["metadata"]["annotations"].get("exomem.io/hold") is None

        cluster.observations[owner] = _observed_from_applied(cluster, owner)
        await _pass(connection, cluster, now + timedelta(seconds=10))
        assert statefulset(owner)["spec"]["replicas"] == 0
        assert statefulset(owner)["spec"]["template"]["spec"]["containers"][0]["image"] == IMAGE_B
        assert "exomem.io/hold" not in statefulset(owner)["metadata"]["annotations"]
        assert (await db.read_rollout(connection)).last_good_image == IMAGE_B

        cluster.observations[owner] = _observed_from_applied(cluster, owner)
        await _pass(connection, cluster, now + timedelta(seconds=15))
        assert statefulset(tenant)["metadata"]["annotations"].get("exomem.io/hold") == "upgrade"
    finally:
        await connection.close()
        await admin.close()


async def test_the_readiness_timeout_pause_is_written_before_the_restore_switch_is_applied(cell_db: CellDatabase) -> None:
    # D6 step 4.1: a crash between the two leaves the rollout paused.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))

    class _DiesAfterApply(FakeClusterGateway):
        dying = False

        def apply_all(self, manifests: list[dict]) -> None:
            super().apply_all(manifests)
            # Objects are applied one at a time; die once the StatefulSet,
            # which carries the restore switch, has landed.
            if self.dying and any(manifest["kind"] == "StatefulSet" for manifest in manifests):
                raise RuntimeError("cellctl killed right after the apply landed")

    cluster = _DiesAfterApply()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge(connection, cluster, cell_id, now - timedelta(minutes=5))
        await _set_cell_image(cell_db, IMAGE_B)
        now = await _drive_to_first_target_apply(connection, cluster, cell_id, now)
        await _pass(connection, cluster, now)  # target applied
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id, pod_ready=False, ready_pod_image=None)
        cluster.dying = True
        await _pass(connection, cluster, now + reconcile.DEFAULT_RECONCILE_CONFIG.upgrade_ready_deadline + timedelta(minutes=1))
        statefulset = cluster.applied[(namespace_name(cell_id), "StatefulSet", "cell")]
        assert statefulset["metadata"]["annotations"]["exomem.io/hold"] == "restore"
        rollout = await db.read_rollout(connection)
        assert (rollout.paused, rollout.error_code) == (True, "UPGRADE_READINESS_TIMEOUT")
    finally:
        await connection.close()


async def test_a_missed_readiness_deadline_leaves_each_upgrade_step_in_the_log(cell_db: CellDatabase, caplog) -> None:
    # The pause alone cannot say when the target was applied, how long the pod stayed not ready, or when the
    # restore started; these lines keep that evidence. An unchanged step is not logged again.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge(connection, cluster, cell_id, now - timedelta(minutes=5))
        await _set_cell_image(cell_db, IMAGE_B)
        with caplog.at_level(logging.INFO, logger="cellctl"):
            await _pass(connection, cluster, now, memory=memory)  # hold starts, scaled to 0
            cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
            await _pass(connection, cluster, now + timedelta(seconds=5), memory=memory)  # backup Job runs
            cluster.observations[cell_id] = _observed_from_applied(
                cluster, cell_id, backup_job_succeeded=True, backup_job_snapshot_id=_ATTEMPT_SNAPSHOT
            )
            await _pass(connection, cluster, now + timedelta(seconds=35), memory=memory)  # snapshot recorded
            cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
            await _pass(connection, cluster, now + timedelta(seconds=40), memory=memory)  # target applied
            cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id, pod_ready=False,
                                                                   ready_pod_image=None)
            await _pass(connection, cluster, now + timedelta(minutes=2), memory=memory)
            waiting = [line for line in caplog.messages if f"cell {cell_id} upgrade step" in line]
            await _pass(connection, cluster, now + timedelta(minutes=3), memory=memory)
            unchanged = [line for line in caplog.messages if f"cell {cell_id} upgrade step" in line]
            await _pass(connection, cluster, now + reconcile.DEFAULT_RECONCILE_CONFIG.upgrade_ready_deadline
                        + timedelta(minutes=2), memory=memory)
        steps = [line for line in caplog.messages if f"cell {cell_id} upgrade step" in line]
        assert unchanged == waiting
        assert "hold=upgrade" in steps[0] and "replicas=0" in steps[0]
        assert any("backup_job=True" in line for line in steps)
        assert "pod_ready=False" in waiting[-1] and "applies_target=True" in waiting[-1]
        assert "hold=restore" in steps[-1] and "error=UPGRADE_READINESS_TIMEOUT" in steps[-1]
        assert "target_applied_at=2026-01-01T12:00:40" in steps[-1]
        waited = int(steps[-1].split("waited_seconds=")[1].split()[0])
        assert waited > reconcile.DEFAULT_RECONCILE_CONFIG.upgrade_ready_deadline.total_seconds()
    finally:
        await connection.close()


def _rebuild_answer(phase: str, result: str | None = None, *, state: str = "unavailable") -> bytes:
    # The not-ready answer of a cell rebuilding its catalogue, as the cell builds it (tests/test_runtime_readiness.py).
    reasons = [f"retrieval_{state}"] if state != "ready" else ["coordinator_unhealthy"]
    return json.dumps({"status": "not_ready", "reasons": reasons,
                       "retrieval": {"state": state, "admitted": state == "ready",
                                     "repair": {"phase": phase, "age_seconds": 600.0, "last_result": result}}}).encode()


async def _waiting_target(cell_db: CellDatabase, connection, cluster: FakeClusterGateway, cell_id: str,
                          now: datetime) -> datetime:
    """Converge a cell, start an attempt and apply its target; leave the target not ready. Returns its apply time."""
    await _converge(connection, cluster, cell_id, now - timedelta(minutes=5))
    await _set_cell_image(cell_db, IMAGE_B)
    applied = await _drive_to_first_target_apply(connection, cluster, cell_id, now)
    await _pass(connection, cluster, applied)  # target applied
    cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id, pod_ready=False, ready_pod_image=None)
    return applied


def _statefulset(cluster: FakeClusterGateway, cell_id: str) -> dict:
    return cluster.applied[(namespace_name(cell_id), "StatefulSet", "cell")]


async def _keep_reading(connection, cluster: FakeClusterGateway, cell_id: str, start: datetime, end: datetime,
                        step: timedelta = timedelta(minutes=1), **observed) -> None:
    """Passes from `start` to `end`, each reading back what the last applied, the target still not ready."""
    at = start
    while at <= end:
        await _pass(connection, cluster, at)
        if _statefulset(cluster, cell_id)["metadata"]["annotations"].get("exomem.io/hold") != "upgrade":
            return
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id, pod_ready=False,
                                                               ready_pod_image=None, **observed)
        at += step


async def test_a_target_rebuilding_its_catalogue_keeps_waiting_past_the_readiness_deadline(cell_db: CellDatabase) -> None:
    # automate-cloud-releases D10: a large cell's first start rebuilds the whole catalogue and answers 503 meanwhile.
    # Each pass runs with a fresh LoopMemory, as after a cellctl restart: the evidence lives on the StatefulSet.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    deadline = reconcile.DEFAULT_RECONCILE_CONFIG.upgrade_ready_deadline
    try:
        applied = await _waiting_target(cell_db, connection, cluster, cell_id, now)
        cluster.target_readiness[cell_id] = _rebuild_answer("building")
        await _keep_reading(connection, cluster, cell_id, applied + timedelta(minutes=1), applied + 2 * deadline)
        assert _statefulset(cluster, cell_id)["metadata"]["annotations"]["exomem.io/hold"] == "upgrade"
        assert cell_id in cluster.target_reads
        rollout = await db.read_rollout(connection)
        assert rollout.paused is False

        # The rebuild publishes; the answer shows it before the kubelet marks the pod Ready.
        cluster.target_readiness[cell_id] = _rebuild_answer("idle", "published")
        await _pass(connection, cluster, applied + 2 * deadline + timedelta(seconds=30))
        assert _statefulset(cluster, cell_id)["metadata"]["annotations"]["exomem.io/hold"] == "upgrade"
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        await _pass(connection, cluster, applied + 2 * deadline + timedelta(minutes=1))
        assert "exomem.io/hold" not in _statefulset(cluster, cell_id)["metadata"]["annotations"]
        assert (await db.read_rollout(connection)).last_good_image == IMAGE_B
    finally:
        await connection.close()


async def test_a_target_restarted_during_its_rebuild_still_completes_the_upgrade(cell_db: CellDatabase) -> None:
    # automate-cloud-releases D10: the restarted process answers nothing for a while and then rebuilds from nothing.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    minute = timedelta(minutes=1)
    try:
        applied = await _waiting_target(cell_db, connection, cluster, cell_id, now)
        cluster.target_readiness[cell_id] = _rebuild_answer("building")
        restarted = applied + reconcile.DEFAULT_RECONCILE_CONFIG.upgrade_ready_deadline + 5 * minute
        await _keep_reading(connection, cluster, cell_id, applied + minute, restarted)

        del cluster.target_readiness[cell_id]
        silent_until = restarted + decide_module.REBUILD_PROGRESS_TOLERANCE - 2 * minute
        await _keep_reading(connection, cluster, cell_id, restarted + minute, silent_until, target_pod_restarts=1)
        cluster.target_readiness[cell_id] = _rebuild_answer("building")
        await _keep_reading(connection, cluster, cell_id, silent_until + minute, silent_until + 60 * minute,
                            target_pod_restarts=1)
        assert _statefulset(cluster, cell_id)["metadata"]["annotations"]["exomem.io/hold"] == "upgrade"

        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id, target_pod_restarts=1)
        await _pass(connection, cluster, silent_until + 61 * minute)
        assert "exomem.io/hold" not in _statefulset(cluster, cell_id)["metadata"]["annotations"]
        rollout = await db.read_rollout(connection)
        assert (rollout.paused, rollout.last_good_image) == (False, IMAGE_B)
    finally:
        await connection.close()


async def test_an_upgrade_brings_the_current_liveness_timing_and_a_routine_apply_does_not(cell_db: CellDatabase) -> None:
    # automate-cloud-releases D10: the timing alone never replaces a pod. A target that an earlier cellctl applied
    # keeps the pod that is rebuilding, and the next target gets the current timing.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge(connection, cluster, cell_id, now - timedelta(minutes=5))
        assert _liveness_timing(_statefulset(cluster, cell_id)) == LIVENESS_TIMING
        _render_earlier_liveness(cluster, cell_id)
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        await _set_cell_image(cell_db, IMAGE_B)
        applied = await _drive_to_first_target_apply(connection, cluster, cell_id, now)
        await _pass(connection, cluster, applied)
        assert _statefulset(cluster, cell_id)["spec"]["template"]["spec"]["containers"][0]["image"] == IMAGE_B
        assert _liveness_timing(_statefulset(cluster, cell_id)) == LIVENESS_TIMING

        waiting = _render_earlier_liveness(cluster, cell_id)
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id, pod_ready=False, ready_pod_image=None)
        await _pass(connection, cluster, applied + timedelta(minutes=1))
        assert _statefulset(cluster, cell_id)["spec"]["template"] == waiting
    finally:
        await connection.close()


async def test_a_storage_raise_replaces_the_pod_by_its_digest_and_a_pass_without_one_keeps_it(
    cell_db: CellDatabase,
) -> None:
    # automate-cloud-releases D10: an unchanged cell keeps the earlier timing for every pass. A raise re-applies the
    # cell as a digest change, which waits for the cell's window and replaces its pod with either timing.
    from cellctl.manifests import RENDER_DIGEST_ANNOTATION

    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge(connection, cluster, cell_id, now - timedelta(minutes=5))
        serving = _render_earlier_liveness(cluster, cell_id)
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        await _pass(connection, cluster, now)
        assert _statefulset(cluster, cell_id)["spec"]["template"] == serving

        await _set_storage(cell_db, cell_id, 20)
        await _pass(connection, cluster, now + timedelta(minutes=1))
        raised = deepcopy(_statefulset(cluster, cell_id)["spec"]["template"])
        assert _liveness_timing(_statefulset(cluster, cell_id)) == LIVENESS_TIMING
        raised["spec"]["containers"][0]["livenessProbe"].update(EARLIER_LIVENESS_TIMING)
        assert raised != serving  # the earlier timing would not have kept this pod
        digest = raised["metadata"]["annotations"].pop(RENDER_DIGEST_ANNOTATION)
        assert digest != serving["metadata"]["annotations"].pop(RENDER_DIGEST_ANNOTATION)
        assert raised == serving
    finally:
        await connection.close()


async def test_every_waiting_target_is_read_in_one_batch_per_pass(cell_db: CellDatabase) -> None:
    # automate-cloud-releases D10: a catalogue-identity release can leave a target waiting on every node at once;
    # one read per row would add each unreadable target's timeout to the pass.
    cells = ("aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb")
    for cell_id in cells:
        await _seed_cell(cell_db, cell_id, f"tenant-{cell_id[0]}")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        for cell_id in cells:
            await _converge(connection, cluster, cell_id, now - timedelta(minutes=5))
        for cell_id in cells:
            cluster.observations[cell_id] = _observed_from_applied(
                cluster, cell_id, statefulset_hold_kind="upgrade", statefulset_target_applied_at=now,
                pod_ready=False, ready_pod_image=None)
        cluster.target_read_batches.clear()
        await _pass(connection, cluster, now + timedelta(minutes=1))
        assert cluster.target_read_batches == [sorted(cells)]
    finally:
        await connection.close()


async def test_a_failed_batch_read_leaves_the_pass_running(cell_db: CellDatabase, caplog) -> None:
    # automate-cloud-releases D10: the batch read sits outside the row loop; a raise there would leave every cell
    # unreconciled. It leaves the evidence unread instead, which extends no deadline.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))

    class _BrokenReads(FakeClusterGateway):
        def read_target_readiness(self, addresses: dict[str, str]) -> dict[str, bytes]:
            raise RuntimeError("event loop closed")

    cluster = _BrokenReads()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        applied = await _waiting_target(cell_db, connection, cluster, cell_id, now)
        with caplog.at_level(logging.WARNING, logger="cellctl"):
            await _pass(connection, cluster, applied + reconcile.DEFAULT_RECONCILE_CONFIG.upgrade_ready_deadline
                        + timedelta(minutes=1))
        assert "readiness answers could not be read" in caplog.text
        assert _statefulset(cluster, cell_id)["metadata"]["annotations"]["exomem.io/hold"] == "restore"
    finally:
        await connection.close()


@pytest.mark.parametrize("ending", ["failed-repair", "restarts", "quiet", "published-not-ready", "repair-after-publish", "cap"])
async def test_a_rebuild_wait_ends_on_failure_evidence_or_at_the_cap(cell_db: CellDatabase, ending: str) -> None:
    # automate-cloud-releases D10: only positive evidence ends the wait early; the cap bounds it whatever the answers.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    config = reconcile.DEFAULT_RECONCILE_CONFIG
    try:
        applied = await _waiting_target(cell_db, connection, cluster, cell_id, now)
        cluster.target_readiness[cell_id] = _rebuild_answer("building")
        past_deadline = applied + config.upgrade_ready_deadline + timedelta(minutes=5)
        await _keep_reading(connection, cluster, cell_id, applied + timedelta(minutes=1), past_deadline)
        assert _statefulset(cluster, cell_id)["metadata"]["annotations"]["exomem.io/hold"] == "upgrade"

        end = past_deadline + timedelta(minutes=1)
        if ending == "failed-repair":
            cluster.target_readiness[cell_id] = _rebuild_answer("idle", "error")
        elif ending == "restarts":
            cluster.observations[cell_id] = _observed_from_applied(
                cluster, cell_id, pod_ready=False, ready_pod_image=None,
                target_pod_restarts=decide_module.REBUILD_RESTARTS_TOLERATED + 1)
        elif ending in ("quiet", "published-not-ready", "repair-after-publish"):
            # A target whose catalogue published but stays not ready for another reason is a failed release, even
            # while a targeted repair runs over its ready catalogue.
            if ending == "quiet":
                del cluster.target_readiness[cell_id]
            elif ending == "published-not-ready":
                cluster.target_readiness[cell_id] = _rebuild_answer("idle", "published")
            else:
                cluster.target_readiness[cell_id] = _rebuild_answer("targeted", state="ready")
            await _keep_reading(connection, cluster, cell_id, end, end + decide_module.REBUILD_PROGRESS_TOLERANCE)
            end += decide_module.REBUILD_PROGRESS_TOLERANCE + timedelta(minutes=1)
        else:
            await _keep_reading(connection, cluster, cell_id, end, applied + config.upgrade_rebuild_deadline)
            end = applied + config.upgrade_rebuild_deadline + timedelta(minutes=1)
        await _pass(connection, cluster, end)

        assert _statefulset(cluster, cell_id)["metadata"]["annotations"]["exomem.io/hold"] == "restore"
        rollout = await db.read_rollout(connection)
        assert (rollout.paused, rollout.error_code) == (True, "UPGRADE_READINESS_TIMEOUT")
    finally:
        await connection.close()


def test_the_render_digest_covers_the_renderer_version(monkeypatch) -> None:
    # D4: a new cellctl release that changes the rendered manifests bumps
    # RENDER_VERSION, which changes every cell's digest and so reaches cells
    # that already converged.
    row = _clean_row("aaaaaaaaaaaaaaaa", backup_key_version=1, b2_key_version=1)
    before = reconcile._compute_render_digest(row, _cluster_config(), _secrets_config())
    monkeypatch.setattr(reconcile, "RENDER_VERSION", reconcile.RENDER_VERSION + 1)
    after = reconcile._compute_render_digest(row, _cluster_config(), _secrets_config())
    assert before != after


# --- D4 API budget -------------------------------------------------------------


class _CountingGateway(FakeClusterGateway):
    def __init__(self) -> None:
        super().__init__()
        self.observed: list[str] = []

    def observe(self, cell_id: str, namespace: str) -> ClusterObservation:
        self.observed.append(cell_id)
        return super().observe(cell_id, namespace)


class _CountingHetzner(FakeHetznerVolumeProvider):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def get_volume(self, volume_id: str):
        self.calls += 1
        return super().get_volume(volume_id)


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize("observed_generation", [1, None, 0])
async def test_a_row_observed_as_deleted_is_not_observed_again(cell_db: CellDatabase, observed_generation: int | None) -> None:
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a", desired_state="deleted")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _CountingGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await db.write_observed(connection, cell_id, {"observed_state": "deleted", "observed_generation": observed_generation})
        for step in range(3):
            await _pass(connection, cluster, now + timedelta(seconds=5 * step))
        assert cluster.observed == ([] if observed_generation == 1 else [cell_id])
        assert (await db.select_all_rows(connection))[0].observed_generation == 1
    finally:
        await connection.close()


@pytest.mark.usefixtures("staging")
async def test_a_deleting_row_asks_hetzner_at_most_once_a_minute(cell_db: CellDatabase) -> None:
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a", desired_state="deleted")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()  # the namespace is already gone
    hetzner = _CountingHetzner()
    hetzner.add_volume(VolumeInfo(volume_id="vol-1", server_id="node-1", labels={}))
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)

    async def run(at: datetime) -> None:
        await reconcile.reconcile_once(
            connection, cluster, hetzner, _secrets_config(), _cluster_config(), now=at, memory=memory
        )

    try:
        await db.write_observed(connection, cell_id, {"volume_id": "vol-1", "observed_state": "deleting"})
        for step in range(12):  # 55 seconds of 5-second passes
            await run(now + timedelta(seconds=5 * step))
        assert hetzner.calls == 1
        hetzner.remove_volume("vol-1")
        await run(now + timedelta(seconds=60))
        assert hetzner.calls == 2
        await run(now + timedelta(seconds=65))
        await run(now + timedelta(seconds=70))
        row = (await db.select_all_rows(connection))[0]
        assert row.observed_state == "deleted"
        assert hetzner.calls == 2
    finally:
        await connection.close()


async def test_a_converged_rows_unchanged_observation_writes_nothing(cell_db: CellDatabase, monkeypatch) -> None:
    # D4 amendment: observed_at moves only with an observed change. A write
    # per cell per pass is the idle cost that grows with the fleet.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _pass(connection, cluster, now)
        assert (await db.select_all_rows(connection))[0].observed_at == now
        await _converge(connection, cluster, cell_id, now)
        row = (await db.select_all_rows(connection))[0]
        assert row.is_dirty() is False
        writes: list[dict[str, object]] = []

        async def recording_write(_connection, _cell_id, updates):
            writes.append(dict(updates))

        monkeypatch.setattr(db, "write_observed", recording_write)
        await _pass(connection, cluster, now + timedelta(minutes=3))
        assert writes == []
    finally:
        await connection.close()


async def test_a_settled_rows_observed_at_is_refreshed_once_it_is_five_minutes_old(
    cell_db: CellDatabase, monkeypatch
) -> None:
    # Operators read observed_at as "last observed": a healthy cell must not
    # show "observed days ago", and the refresh must not make the pass fast.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge(connection, cluster, cell_id, now)
        writes: list[dict[str, object]] = []
        real_write = db.write_observed

        async def recording_write(connection, row_cell_id, updates):
            writes.append(dict(updates))
            await real_write(connection, row_cell_id, updates)

        monkeypatch.setattr(db, "write_observed", recording_write)
        later = now + timedelta(minutes=5, seconds=1)
        fast = await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(), now=later
        )
        assert (writes, fast) == ([{"observed_at": later}], False)
    finally:
        await connection.close()


# --- D9: a node no longer in the cluster offers no slots ----------------------


class _NodesGateway(FakeClusterGateway):
    def __init__(self) -> None:
        super().__init__()
        self.allocatable: dict[str, int | None] = {}
        self.reserved_nodes: set[str] = set()

    def capacity_inputs(self, *, csi_driver: str):
        return CapacityObservation(nodes=roomy_nodes(*self.allocatable), allocatable=dict(self.allocatable), attachments_used={node: 1 for node in self.allocatable}, reserved_nodes=frozenset(self.reserved_nodes))


async def test_a_vanished_node_gets_zero_slots_and_a_rejoining_node_its_count_back(cell_db: CellDatabase) -> None:
    # D9 (amended): cellctl holds only INSERT and UPDATE on C1c, so a node
    # that left the cluster is zeroed rather than deleted; admission sums
    # cell_slots, so the zero row offers nothing.
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _NodesGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)

    async def slots() -> dict[str, int]:
        records = await connection.fetch("SELECT node, cell_slots FROM exomem_cloud_capacity")
        return {record["node"]: record["cell_slots"] for record in records}

    try:
        # The test runs under the fixture grants: a DELETE would have failed.
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute("DELETE FROM exomem_cloud_capacity WHERE node = 'nobody'")

        cluster.allocatable = {"node-1": 16, "node-2": 16}
        await _pass(connection, cluster, now)
        assert await slots() == {"node-1": 16, "node-2": 16}

        cluster.allocatable = {"node-1": 16}
        await _pass(connection, cluster, now + timedelta(seconds=5))
        assert await slots() == {"node-1": 16, "node-2": 0}

        cluster.allocatable = {"node-1": 16, "node-2": 12}
        await _pass(connection, cluster, now + timedelta(seconds=10))
        assert await slots() == {"node-1": 16, "node-2": 12}
    finally:
        await connection.close()


GIB = 1024**3
_VIEWER, _OTHER = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"


def _viewer_config():
    return dataclasses.replace(_cluster_config(), media_engine_cell_ids={"images": (_VIEWER,)})


def _serving(cell_id: str, node: str, config):
    from cellctl.capacity import PodReservation, quantity

    resources, _placement = config.workload_for_cell(cell_id)
    return PodReservation(node=node, cell_id=cell_id, cpu=quantity(resources.cpu_request),
                          memory=quantity(resources.memory_request))


def _places(pods, homes, *, config=None) -> int:
    """The free and used places of two 8 GiB nodes that hold `pods`."""
    from cellctl.capacity import NodeCapacity, limit_to_schedulable

    config = config or _viewer_config()
    committed = frozenset({_VIEWER, _OTHER})
    observation = CapacityObservation(
        nodes={name: NodeObservation(name=name, cpu=Decimal(8), memory=Decimal(8 * GIB)) for name in ("node-1", "node-2")},
        pods=reconcile._as_configured(config, tuple(pods), homes, committed))
    limited = limit_to_schedulable(
        {name: NodeCapacity(cell_slots=30, attachments_used=1, limit_known=True) for name in observation.nodes},
        observation, committed=committed, resources=config.workload_for_cell("")[0],
        reserve=reconcile._maintenance_reserve(config))
    return sum(value.cell_slots for value in limited.values())


def test_a_stopped_cell_keeps_the_room_that_it_asks_for_again() -> None:
    """A nightly backup stops its cell. Its raised memory must not be sold meanwhile."""
    from cellctl.capacity import PodReservation

    config = _viewer_config()
    homes = {_VIEWER: "node-1", _OTHER: "node-2"}
    viewer, other = _serving(_VIEWER, "node-1", config), _serving(_OTHER, "node-2", config)
    jobs = [PodReservation(node=homes[cell], cell_id=cell, cpu=Decimal("0.1"), memory=Decimal(GIB // 4), job=True)
            for cell in (_VIEWER, _OTHER)]
    serving = _places([viewer, other], homes)
    assert _places([other], homes) == serving
    assert _places([other, jobs[0]], homes) == serving
    assert _places(jobs, homes) == serving
    # An unknown home may only lower the count.
    assert _places([other, jobs[0]], {}) <= serving


def test_a_selected_raise_counts_before_the_cell_restarts_with_it() -> None:
    plain = _cluster_config()
    running = [_serving(_VIEWER, "node-1", plain), _serving(_OTHER, "node-2", plain)]
    homes = {_VIEWER: "node-1", _OTHER: "node-2"}
    raised = [_serving(_VIEWER, "node-1", _viewer_config()), running[1]]
    assert _places(running, homes) == _places(raised, homes) < _places(running, homes, config=plain)


async def test_a_stopped_cell_counts_on_the_node_it_last_ran_on(cell_db: CellDatabase, monkeypatch) -> None:
    """The row keeps the first node, and a restart on another one does not change it."""
    from cellctl.capacity import PodReservation

    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))

    class _MovedCell(_NodesGateway):
        pods: tuple = ()

        def capacity_inputs(self, *, csi_driver: str):
            return dataclasses.replace(super().capacity_inputs(csi_driver=csi_driver), pods=self.pods)

    cluster = _MovedCell()
    cluster.allocatable = {"node-1": 16, "node-2": 16}
    homes = []
    original = reconcile._as_configured
    monkeypatch.setattr(reconcile, "_as_configured", lambda config, pods, home_nodes, committed: homes.append(
        dict(home_nodes)) or original(config, pods, home_nodes, committed))
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await connection.execute("UPDATE exomem_cloud_cells SET node = 'node-1' WHERE cell_id = $1", cell_id)
        await _pass(connection, cluster, now, memory=memory)  # a restarted cellctl has seen no pod yet
        cluster.pods = (PodReservation(node="node-2", cell_id=cell_id, cpu=Decimal("0.1"), memory=Decimal(GIB)),)
        await _pass(connection, cluster, now, memory=memory)
        cluster.pods = ()
        await _pass(connection, cluster, now, memory=memory)
        cluster.allocatable = {"node-1": 16}
        await _pass(connection, cluster, now, memory=memory)
    finally:
        await connection.close()
    assert homes == [{}, {cell_id: "node-2"}, {cell_id: "node-2"}, {}]


# --- D4 content-private logging -------------------------------------------------

_LEAK_SENTINEL = "cell-bearer-SENTINEL-5f1c"


class _LeakyResponse:
    status = 429
    reason = "Too Many Requests"
    data = f'{{"kind":"Secret","data":{{"cell-token":"{_LEAK_SENTINEL}"}}}}'

    def getheaders(self):
        return {"X-Echo": _LEAK_SENTINEL}


def _leaky_api_exception() -> ApiException:
    return ApiException(http_resp=_LeakyResponse())


def _rendered(caplog) -> str:
    # The formatter main.py's logging.basicConfig installs; it appends the
    # traceback (and with it str(exception)) for any record with exc_info.
    import logging

    formatter = logging.Formatter(logging.BASIC_FORMAT)
    return "\n".join(formatter.format(record) for record in caplog.records)


class _LeakyGateway(FakeClusterGateway):
    def __init__(self, where: str) -> None:
        super().__init__()
        self.where = where

    def observe(self, cell_id: str, namespace: str) -> ClusterObservation:
        if self.where == "observe":
            raise _leaky_api_exception()
        return super().observe(cell_id, namespace)

    def apply_all(self, manifests: list[dict]) -> None:
        if self.where == "apply":
            raise _leaky_api_exception()
        super().apply_all(manifests)

    def capacity_inputs(self, *, csi_driver: str):
        if self.where == "capacity":
            raise _leaky_api_exception()
        return CapacityObservation()

    def list_cell_namespaces(self) -> dict[str, str]:
        if self.where == "orphans":
            raise _leaky_api_exception()
        return {}


async def test_a_failing_row_logs_its_class_status_and_reason_never_the_response_body(cell_db: CellDatabase, caplog) -> None:
    import logging

    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    expected_line = {
        "apply": f"cell {cell_id}",
        "observe": f"cell {cell_id}",
        "capacity": "capacity read failed",
        "orphans": "orphan check failed",
    }
    try:
        for where, marker in expected_line.items():
            caplog.clear()
            with caplog.at_level(logging.DEBUG, logger="cellctl"):
                await _pass(connection, _LeakyGateway(where), datetime(2026, 1, 1, 12, tzinfo=UTC))
            text = _rendered(caplog)
            error_lines = [line for line in text.splitlines() if marker in line and "ApiException" in line]
            assert error_lines, (where, text)
            assert "status=429" in error_lines[0] and "Too Many Requests" in error_lines[0], (where, error_lines[0])
            assert _LEAK_SENTINEL not in text, (where, text)
    finally:
        await connection.close()


class _LeakyRefusalResponse(_LeakyResponse):
    status = 422
    reason = "Unprocessable Entity"


class _LeakySecretRefusalGateway(FakeClusterGateway):
    def apply_all(self, manifests: list[dict]) -> None:
        for manifest in manifests:
            if manifest["kind"] == "Secret":
                raise ApiException(http_resp=_LeakyRefusalResponse())
            super().apply_all([manifest])


async def test_a_refused_object_is_logged_by_kind_and_name_never_its_body(cell_db: CellDatabase, caplog) -> None:
    import logging

    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    try:
        with caplog.at_level(logging.DEBUG, logger="cellctl"):
            await _pass(connection, _LeakySecretRefusalGateway(), datetime(2026, 1, 1, 12, tzinfo=UTC))
        text = _rendered(caplog)
        assert f"cell {cell_id}: Secret cell-credentials status=422 reason=Unprocessable Entity" in text, text
        assert _LEAK_SENTINEL not in text, text
    finally:
        await connection.close()


async def test_a_failing_pass_logs_only_the_exception_class(cell_db: CellDatabase, monkeypatch, caplog) -> None:
    import logging

    async def leaking_pass(*args, **kwargs):
        raise RuntimeError(_LEAK_SENTINEL)

    monkeypatch.setattr(reconcile, "reconcile_once", leaking_pass)
    with caplog.at_level(logging.DEBUG, logger="cellctl"):
        task = asyncio.create_task(
            reconcile.run_loop(
                cell_db.dsn(role="exomem_cellctl"), FakeClusterGateway(), FakeHetznerVolumeProvider(),
                _secrets_config(), _cluster_config(),
            )
        )
        try:
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not any("pass failed" in r.getMessage() for r in caplog.records):
                await asyncio.sleep(0.05)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    text = _rendered(caplog)
    assert any("pass failed" in line and "RuntimeError" in line for line in text.splitlines()), text
    assert _LEAK_SENTINEL not in text, text


# --- a row that fails to observe freezes fleet-wide selection -------------------


class _ObserveFailsFor(FakeClusterGateway):
    def __init__(self) -> None:
        super().__init__()
        self.failing: set[str] = set()

    def observe(self, cell_id: str, namespace: str) -> ClusterObservation:
        if cell_id in self.failing:
            raise RuntimeError("simulated observe() failure")
        return super().observe(cell_id, namespace)


async def test_an_owner_that_fails_to_observe_never_lets_a_tenant_become_the_canary(cell_db: CellDatabase) -> None:
    # Dropping the owner's row made the lowest remaining priority the owner,
    # so a tenant started an upgrade on an untested image.
    owner, tenant = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    await _seed_cell(cell_db, owner, "tenant-a")
    await _seed_cell(cell_db, tenant, "tenant-b")
    admin = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await admin.execute("UPDATE exomem_cloud_cells SET rollout_priority = 0 WHERE cell_id = $1", owner)
    finally:
        await admin.close()
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ObserveFailsFor()
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [owner, tenant], now, memory)
        await _set_cell_image(cell_db, IMAGE_B)
        cluster.failing = {owner}
        for step in range(3):
            await _pass(connection, cluster, now + timedelta(seconds=5 * (step + 1)), memory=memory)
            cluster.observations[tenant] = _observed_from_applied(cluster, tenant)
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        assert rows[tenant].hold_kind is None
        statefulset = cluster.applied[(namespace_name(tenant), "StatefulSet", "cell")]
        assert statefulset["metadata"]["annotations"].get("exomem.io/hold") is None
    finally:
        await connection.close()


async def test_a_held_cell_that_fails_to_observe_blocks_a_second_upgrade(cell_db: CellDatabase) -> None:
    # One upgrade at a time: the owner's hold must still count while its
    # observation is failing.
    owner, tenant = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    await _seed_cell(cell_db, owner, "tenant-a")
    await _seed_cell(cell_db, tenant, "tenant-b")
    admin = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await admin.execute("UPDATE exomem_cloud_cells SET rollout_priority = 0 WHERE cell_id = $1", owner)
    finally:
        await admin.close()
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ObserveFailsFor()
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [owner, tenant], now, memory)
        await _set_cell_image(cell_db, IMAGE_B)
        await _pass(connection, cluster, now + timedelta(seconds=5), memory=memory)
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        assert rows[owner].hold_kind == "upgrade"
        cluster.failing = {owner}
        for step in range(3):
            await _pass(connection, cluster, now + timedelta(seconds=10 + 5 * step), memory=memory)
            cluster.observations[tenant] = _observed_from_applied(cluster, tenant)
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        assert rows[tenant].hold_kind is None
    finally:
        await connection.close()


async def test_a_parked_canary_is_published_even_when_a_resumed_rollout_still_names_it(cell_db: CellDatabase) -> None:
    # An owner resume that clears only paused/error_code leaves held_cell_id
    # on the owner; that must not hide CANARY_PARKED.
    owner, tenant = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    await _seed_cell(cell_db, owner, "tenant-a")
    await _seed_cell(cell_db, tenant, "tenant-b")
    admin = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await admin.execute("UPDATE exomem_cloud_cells SET rollout_priority = 0 WHERE cell_id = $1", owner)
    finally:
        await admin.close()
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ObjectRefusingGateway()
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [owner, tenant], now, memory)
        await db.write_rollout(connection, {"paused": False, "error_code": None, "held_cell_id": owner})
        await _set_storage(cell_db, owner, 5, desired_state="read_only")
        cluster.refuse = _refuse_kind(owner, "PersistentVolumeClaim")
        await _pass(connection, cluster, now + timedelta(seconds=5), memory=memory)
        cluster.observations[owner] = _observed_from_applied(cluster, owner)
        await _pass(connection, cluster, now + timedelta(seconds=6), memory=memory)
        await _set_cell_image(cell_db, IMAGE_B)
        await _pass(connection, cluster, now + timedelta(seconds=10), memory=memory)
        rollout = await db.read_rollout(connection)
        assert (rollout.paused, rollout.error_code, rollout.held_cell_id) == (False, "CANARY_PARKED", owner)
    finally:
        await connection.close()


async def test_reverting_storage_gib_unparks_a_refused_pvc_shrink(cell_db: CellDatabase) -> None:
    # storage_gib renders into the PVC and the quota but bumps no generation,
    # so it must be part of the park key, or undoing a refused shrink leaves
    # the row parked for the whole backoff.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ObjectRefusingGateway()
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [cell_id], now, memory)
        await _set_storage(cell_db, cell_id, 5, desired_state="read_only")
        cluster.refuse = _refuse_kind(cell_id, "PersistentVolumeClaim")
        await _pass(connection, cluster, now + timedelta(seconds=5), memory=memory)
        assert (await db.select_all_rows(connection))[0].last_error_code == "MANIFEST_IMMUTABLE"

        await _set_storage(cell_db, cell_id, 10)
        cluster.refuse = None
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        await _pass(connection, cluster, now + timedelta(seconds=10), memory=memory)
        pvc = next(m for (ns, kind, _), m in cluster.applied.items() if ns == namespace_name(cell_id) and kind == "PersistentVolumeClaim")
        assert pvc["spec"]["resources"]["requests"]["storage"] == "10Gi"
        assert (await db.select_all_rows(connection))[0].last_error_code is None
    finally:
        await connection.close()


def test_a_backup_hold_whose_statefulset_is_refused_does_not_hold_the_only_backup_slot() -> None:
    # The hold cannot exit without its StatefulSet, but it must not starve
    # every other cell's nightly backup while it waits.
    stuck, due = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    rows = [
        _clean_row(stuck, last_error_code="MANIFEST_IMMUTABLE", hold_kind="backup"),
        _clean_row(due),
    ]
    observations = {stuck: _served(stuck, statefulset_hold_kind="backup"), due: _served(due)}
    now = datetime(2026, 1, 1, 3, tzinfo=UTC)
    config = dataclasses.replace(reconcile.DEFAULT_RECONCILE_CONFIG, backup_concurrency=1)
    assert reconcile._select_backup_candidates(rows, observations, now, config) == set()
    assert reconcile._select_backup_candidates(rows, observations, now, config, frozenset({stuck})) == {due}


class _JobRefusingGateway(FakeClusterGateway):
    def __init__(self) -> None:
        super().__init__()
        self.job_attempts = 0

    def run_job(self, manifest: dict) -> None:
        self.job_attempts += 1
        raise ApiException(status=403, reason="refused by the test")


async def test_a_refused_backup_job_is_recorded_parked_and_retried_on_the_backoff(cell_db: CellDatabase) -> None:
    # A Job apply refusal is a D4 refusal like any other: the pass's row
    # updates still land, the row records MANIFEST_IMMUTABLE, and the Job is
    # retried on the backoff, never at loop speed.
    from cellctl.manifests import HOLD_ANNOTATION

    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _JobRefusingGateway()
    memory = reconcile.LoopMemory()
    window = datetime(2026, 1, 2, 2, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [cell_id], window - timedelta(hours=3), memory)
        await _pass(connection, cluster, window, memory=memory)  # the backup hold starts
        assert _statefulset(cluster, cell_id)["metadata"]["annotations"].get(HOLD_ANNOTATION) == "backup"
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id, pod_exists=False, pod_ready=False)
        for step in range(12):  # one minute of passes
            await _pass(connection, cluster, window + timedelta(seconds=5 * (step + 1)), memory=memory)
        row = (await db.select_all_rows(connection))[0]
        assert row.last_error_code == "MANIFEST_IMMUTABLE"
        assert row.observed_state == "stopping"
        assert cluster.job_attempts == 1
    finally:
        await connection.close()


def test_a_failed_restore_stops_blocking_the_fleet_only_once_the_owner_resumes_the_rollout() -> None:
    # Keyed on the hold's age, not its error code: a refusal inside the hold
    # overwrites RESTORE_FAILED with MANIFEST_IMMUTABLE.
    from cellctl.rollout import select_upgrade_candidates

    owner, broken, tenant = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb", "cccccccccccccccc"
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    config = reconcile.DEFAULT_RECONCILE_CONFIG
    old_hold = now - config.restore_bound - timedelta(minutes=1)
    rows = [
        _clean_row(owner, rollout_priority=0, observed_image=IMAGE_B),
        _clean_row(
            broken, rollout_priority=1, observed_image=IMAGE_A, hold_kind="restore",
            hold_started_at=old_hold, last_error_code="MANIFEST_IMMUTABLE",
        ),
        _clean_row(tenant, rollout_priority=2, observed_image=IMAGE_A),
    ]
    observations = {
        owner: _served(owner, statefulset_image=IMAGE_B),
        broken: _served(broken, statefulset_hold_kind="restore", statefulset_hold_started_at=old_hold, pod_ready=False),
        tenant: _served(tenant),
    }

    def pick(rollout: RolloutRow) -> set[str]:
        restoring = any(
            reconcile._restore_blocks_upgrades(row, observations[row.cell_id], rollout, now, config) for row in rows
        )
        return select_upgrade_candidates(rows, observations, rollout, IMAGE_B, now=now, restore_active=restoring, concurrency_per_node=1)

    assert pick(RolloutRow(paused=True)) == set()
    assert pick(RolloutRow(paused=False)) == {tenant}
    # A restore hold still inside its bound blocks either way.
    young = now - timedelta(minutes=5)
    observations[broken] = dataclasses.replace(observations[broken], statefulset_hold_started_at=young)
    assert reconcile._restore_blocks_upgrades(rows[1], observations[broken], RolloutRow(paused=False), now, config)


async def test_an_unobserved_cell_does_not_stop_the_rest_of_the_fleets_backups(cell_db: CellDatabase) -> None:
    due, broken = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    await _seed_cell(cell_db, due, "tenant-a")
    await _seed_cell(cell_db, broken, "tenant-b")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ObserveFailsFor()
    memory = reconcile.LoopMemory()
    window = datetime(2026, 1, 2, 3, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [due, broken], window - timedelta(hours=4), memory)
        cluster.failing = {broken}
        await _pass(connection, cluster, window, memory=memory)
        statefulset = cluster.applied[(namespace_name(due), "StatefulSet", "cell")]
        assert statefulset["metadata"]["annotations"].get("exomem.io/hold") == "backup"
    finally:
        await connection.close()


def test_an_unobserved_cell_whose_row_holds_a_backup_still_occupies_its_slot() -> None:
    due, broken = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    rows = [_clean_row(due)]
    observations = {due: _served(due)}
    now = datetime(2026, 1, 1, 3, tzinfo=UTC)
    config = dataclasses.replace(reconcile.DEFAULT_RECONCILE_CONFIG, backup_concurrency=1)
    held = [_clean_row(broken, hold_kind="backup")]
    assert reconcile._select_backup_candidates(rows, observations, now, config) == {due}
    assert reconcile._select_backup_candidates(rows, observations, now, config, unobserved=held) == set()


async def test_the_pass_is_skipped_without_the_isolation_policy_too(cell_db: CellDatabase) -> None:
    # A fresh cell namespace has no NetworkPolicy until cellctl applies one;
    # the isolation policy is what keeps a pod out of it until then.
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    cluster.admission_missing = {"exomem-cellctl-isolation"}
    try:
        await _pass(connection, cluster, datetime(2026, 1, 1, 12, tzinfo=UTC))
        assert cluster.applied == {}
        assert ("exomem-cellctl-isolation", "exomem-cellctl-isolation", "default-deny") in cluster.admission_checks
    finally:
        await connection.close()


# --- D4 amendment: idle cadence, fast while anything is in transition -----------


async def test_only_a_settled_fleet_drops_to_the_idle_cadence(cell_db: CellDatabase) -> None:
    # reconcile_once says whether the next pass must come at the fast
    # cadence. A pod that turns NotReady is followed at the fast cadence
    # until it is Ready again; a converged fleet goes idle.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)

    async def fast(at: datetime) -> bool:
        return await reconcile.reconcile_once(
            connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), _cluster_config(), now=at
        )

    try:
        assert await fast(now) is True  # a new cell is provisioning
        await _converge(connection, cluster, cell_id, now)
        assert await fast(now + timedelta(seconds=30)) is False

        served = cluster.observations[cell_id]
        cluster.observations[cell_id] = dataclasses.replace(served, pod_ready=False, ready_pod_image=None)
        assert await fast(now + timedelta(seconds=60)) is True  # the flip itself
        assert await fast(now + timedelta(seconds=65)) is True  # still not Ready
        cluster.observations[cell_id] = served
        assert await fast(now + timedelta(seconds=70)) is True  # back to Ready
        assert await fast(now + timedelta(seconds=75)) is False
    finally:
        await connection.close()


async def test_an_idle_loop_waits_the_idle_interval_until_a_notification_wakes_it(
    cell_db: CellDatabase, monkeypatch
) -> None:
    # The idle cadence is only safe because a desired-state change still
    # wakes the loop at once; once woken into a transition it polls fast.
    monkeypatch.setattr(reconcile, "FAST_POLL_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(reconcile, "IDLE_POLL_INTERVAL_SECONDS", 3600.0)
    real_pass = reconcile.reconcile_once
    passes: list[float] = []

    async def counted(*args, **kwargs):
        passes.append(time.monotonic())
        return await real_pass(*args, **kwargs)

    monkeypatch.setattr(reconcile, "reconcile_once", counted)
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    await owner.execute(
        "INSERT INTO exomem_cloud_settings (key, value) VALUES ('cell_image', to_jsonb($1::text)) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        IMAGE_A,
    )
    task = asyncio.create_task(
        reconcile.run_loop(
            cell_db.dsn(role="exomem_cellctl"), FakeClusterGateway(), FakeHetznerVolumeProvider(),
            _secrets_config(), _cluster_config(),
        )
    )
    try:
        await asyncio.sleep(0.5)
        assert len(passes) == 1, "an empty fleet was polled at the fast cadence"
        tenant = await insert_tenant(owner, "tenant-idle")
        await owner.execute(
            "INSERT INTO exomem_cloud_cells (cell_id, tenant_id, desired_state) VALUES ('aaaaaaaaaaaaaaaa', $1, 'running')",
            tenant,
        )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(passes) < 4:
            await asyncio.sleep(0.05)
        assert len(passes) >= 4, "the notification did not wake the idle loop into the fast cadence"
    finally:
        await owner.close()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


# --- ready is an observation, never a memory -----------------------------------


async def test_a_converged_cell_whose_pod_turns_not_ready_is_observed_not_ready_and_back(
    cell_db: CellDatabase, monkeypatch
) -> None:
    # Ready is an observation: it follows the pod both ways, on the next
    # pass. Readiness alone never re-applies the cell's manifests, keeps the
    # served observed_state (so nightly backups still select it) and writes
    # the row only when readiness flips.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))

    class _CountingGateway(FakeClusterGateway):
        applies = 0

        def apply_all(self, manifests: list[dict]) -> None:
            self.applies += 1
            super().apply_all(manifests)

    cluster = _CountingGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    writes: list[dict[str, object]] = []
    real_write = db.write_observed

    async def recording_write(connection, row_cell_id, updates):
        writes.append(dict(updates))
        await real_write(connection, row_cell_id, updates)

    try:
        await _converge(connection, cluster, cell_id, now)
        row = (await db.select_all_rows(connection))[0]
        assert (row.ready, row.observed_state, row.is_dirty()) == (True, "running", False)

        monkeypatch.setattr(db, "write_observed", recording_write)
        applies_before = cluster.applies
        cluster.observations[cell_id] = dataclasses.replace(cluster.observations[cell_id], pod_ready=False, ready_pod_image=None)
        writes.clear()
        for step in range(3):
            at = now + timedelta(seconds=10 + 5 * step)
            await _pass(connection, cluster, at)
            row = (await db.select_all_rows(connection))[0]
            assert (row.ready, row.observed_state) == (False, "running"), step
        assert writes == [{"ready": False, "observed_at": now + timedelta(seconds=10)}]
        assert cluster.applies == applies_before
        # Still backed up while NotReady: the volume is intact.
        window = datetime(2026, 1, 2, 3, tzinfo=UTC)
        config = reconcile.DEFAULT_RECONCILE_CONFIG
        assert cell_id in reconcile._select_backup_candidates([row], {cell_id: cluster.observations[cell_id]}, window, config)

        cluster.observations[cell_id] = dataclasses.replace(cluster.observations[cell_id], pod_ready=True, ready_pod_image=IMAGE_A)
        writes.clear()
        await _pass(connection, cluster, now + timedelta(seconds=25))
        row = (await db.select_all_rows(connection))[0]
        assert (row.ready, row.observed_state) == (True, "running")
        assert writes == [{"ready": True, "observed_at": now + timedelta(seconds=25)}]
        assert cluster.applies == applies_before
    finally:
        await connection.close()


async def test_a_converged_cell_left_scaled_down_is_applied_again(cell_db: CellDatabase) -> None:
    # An operator who scales a served cell down (the node-loss runbook's
    # step 4.3, or the vault import's swap) relies on cellctl starting it
    # again when it resumes. The readiness shortcut only observed such a row,
    # so the cell stayed down with its claim in place (drill 4.2).
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    namespace = namespace_name(cell_id)
    try:
        await _converge(connection, cluster, cell_id, now)
        cluster.observations[cell_id] = dataclasses.replace(
            cluster.observations[cell_id], statefulset_replicas=0,
            pod_exists=False, pod_uses_volume=False, pod_ready=False, ready_pod_image=None,
        )
        events_before = len(cluster.events)

        await _pass(connection, cluster, now + timedelta(seconds=10))

        assert ("apply_statefulset", namespace, 1) in cluster.events[events_before:]
    finally:
        await connection.close()


async def test_a_converged_cell_whose_claim_is_gone_reports_its_volume_missing(cell_db: CellDatabase) -> None:
    # D4: a cell whose row records a volume never gets a fresh claim; its row
    # says VOLUME_MISSING so an operator looks. The readiness shortcut kept a
    # served row from ever reaching that decision.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        for _ in range(3):
            await _pass(connection, cluster, now)
            cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id, pvc_volume_id="vol-1")
        assert (await db.select_all_rows(connection))[0].volume_id == "vol-1"
        cluster.observations[cell_id] = dataclasses.replace(
            cluster.observations[cell_id], pvc_exists=False, pvc_bound=False, pvc_volume_id=None,
            pod_exists=False, pod_uses_volume=False, pod_ready=False, ready_pod_image=None,
        )

        await _pass(connection, cluster, now + timedelta(seconds=10))

        row = (await db.select_all_rows(connection))[0]
        assert (row.last_error_code, row.volume_id) == ("VOLUME_MISSING", "vol-1")
    finally:
        await connection.close()


async def test_a_parked_refused_row_follows_its_pods_readiness_both_ways(cell_db: CellDatabase) -> None:
    # A parked MANIFEST_IMMUTABLE row is not dirty, but its ready is still
    # an observation: it recovers on the next pass, not after the backoff.
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ObjectRefusingGateway()
    memory = reconcile.LoopMemory()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [cell_id], now, memory)
        await _set_storage(cell_db, cell_id, 5, desired_state="read_only")
        cluster.refuse = _refuse_kind(cell_id, "PersistentVolumeClaim")
        await _pass(connection, cluster, now + timedelta(seconds=5), memory=memory)
        cluster.observations[cell_id] = _observed_from_applied(cluster, cell_id)
        await _pass(connection, cluster, now + timedelta(seconds=10), memory=memory)
        row = (await db.select_all_rows(connection))[0]
        assert (row.last_error_code, row.ready) == ("MANIFEST_IMMUTABLE", True)

        cluster.observations[cell_id] = dataclasses.replace(cluster.observations[cell_id], pod_ready=False, ready_pod_image=None)
        await _pass(connection, cluster, now + timedelta(seconds=15), memory=memory)
        assert (await db.select_all_rows(connection))[0].ready is False
        cluster.observations[cell_id] = dataclasses.replace(cluster.observations[cell_id], pod_ready=True, ready_pod_image=IMAGE_A)
        await _pass(connection, cluster, now + timedelta(seconds=20), memory=memory)
        assert (await db.select_all_rows(connection))[0].ready is True
    finally:
        await connection.close()


def test_the_rollout_gate_reads_readiness_observed_this_pass() -> None:
    from cellctl.rollout import should_attempt_upgrade

    row = _clean_row("aaaaaaaaaaaaaaaa", observed_image=IMAGE_A)
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    ready = _served("aaaaaaaaaaaaaaaa")
    assert should_attempt_upgrade(row, RolloutRow(), ready, IMAGE_B, now=now)
    not_ready = dataclasses.replace(ready, pod_ready=False, ready_pod_image=None)
    # The row still says ready from an earlier pass; the pod does not.
    assert not should_attempt_upgrade(row, RolloutRow(), not_ready, IMAGE_B, now=now)


def test_dedicated_selection_changes_only_the_selected_render_digest() -> None:
    row = CellRow(cell_id="aaaaaaaaaaaaaaaa", tenant_id=tenant_uuid("a"), storage_gib=10,
                  rollout_priority=1, desired_state="running", desired_image=None, generation=1)
    baseline = reconcile._compute_render_digest(row, _cluster_config(), _secrets_config())
    other = dataclasses.replace(_cluster_config(), dedicated_cell_ids=("bbbbbbbbbbbbbbbb",))
    selected = dataclasses.replace(_cluster_config(), dedicated_cell_ids=(row.cell_id,))
    assert reconcile._compute_render_digest(row, other, _secrets_config()) == baseline
    assert reconcile._compute_render_digest(row, selected, _secrets_config()) != baseline


def test_a_changed_passage_matrix_budget_moves_the_render_digest() -> None:
    # The digest decides which cells roll; a budget it ignored would never reach a running cell.
    row = CellRow(cell_id="aaaaaaaaaaaaaaaa", tenant_id=tenant_uuid("a"), storage_gib=10,
                  rollout_priority=1, desired_state="running", desired_image=None, generation=1)
    larger = dataclasses.replace(_cluster_config(), resources=ResourceSettings(passage_matrix_budget="1Gi"))
    assert reconcile._compute_render_digest(row, larger, _secrets_config()) != (
        reconcile._compute_render_digest(row, _cluster_config(), _secrets_config())
    )


async def test_reserved_node_publishes_zero_general_slots_with_real_attachment_count(cell_db: CellDatabase) -> None:
    cluster = _NodesGateway()
    cluster.allocatable = {"shared": 16, "reserved": 16}
    cluster.reserved_nodes = {"reserved"}
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    try:
        await _pass(connection, cluster, datetime(2026, 1, 1, 12, tzinfo=UTC))
        rows = await connection.fetch("SELECT node, cell_slots, attachments_used FROM exomem_cloud_capacity")
        assert {r["node"]: (r["cell_slots"], r["attachments_used"]) for r in rows} == {
            "shared": (16, 1), "reserved": (0, 1)}
    finally:
        await connection.close()


def test_shared_selection_preserves_legacy_and_covers_future_ids_with_maintenance() -> None:
    import dataclasses

    from cellctl.capacity import SharedWorkerPolicy
    from cellctl.manifests import (
        CellManifestSpec,
        ResourceSettings,
        render_backup_job,
        render_restore_job,
        render_statefulset,
    )

    row = CellRow(cell_id="aaaaaaaaaaaaaaaa", tenant_id=tenant_uuid("tenant-a"), storage_gib=10,
                  rollout_priority=1, desired_state="running", desired_image=None, generation=1)
    base = _cluster_config()
    policy = SharedWorkerPolicy(mode="selected", cell_ids=(row.cell_id,), profile="qualified-test",
                                topology_key="topology.kubernetes.io/zone", topology_value="test-zone", occupancy=2,
                                resources=ResourceSettings(cpu_request="1", memory_request="2Gi"), reserve_cpu="0", reserve_memory="0")
    selected = dataclasses.replace(base, shared_worker=policy)
    unselected = dataclasses.replace(row, cell_id="bbbbbbbbbbbbbbbb")
    assert reconcile._compute_render_digest(unselected, selected, _secrets_config()) == reconcile._compute_render_digest(unselected, base, _secrets_config())
    assert reconcile._compute_render_digest(row, selected, _secrets_config()) != reconcile._compute_render_digest(row, base, _secrets_config())
    promoted = dataclasses.replace(selected, shared_worker=dataclasses.replace(policy, mode="all-shared"))
    assert reconcile._compute_render_digest(row, selected, _secrets_config()) == reconcile._compute_render_digest(row, promoted, _secrets_config())
    resources, placement = promoted.workload_for_cell(unselected.cell_id)
    assert resources == policy.resources
    spec = CellManifestSpec(cell_id=unselected.cell_id, image=IMAGE_A, replicas=0, read_only=False,
                            resources=resources, placement=placement, hold_started_at="2026-01-01T00:00:00+00:00")
    workloads = [render_statefulset(spec), render_backup_job(spec, bucket_name="test", endpoint=""),
                 render_restore_job(spec, bucket_name="test", endpoint="", snapshot_id="a" * 64)]
    for workload in workloads:
        pod = workload["spec"]["template"]["spec"]
        assert pod["nodeSelector"] == {"exomem.io/shared-profile": "qualified-test", policy.topology_key: policy.topology_value}
        assert pod["tolerations"] == [{"key": "exomem.io/shared-profile", "operator": "Equal", "value": "qualified-test", "effect": "NoSchedule"}]
    assert workloads[1]["spec"]["template"]["spec"]["containers"][0]["resources"]["requests"] == {"cpu": "100m", "memory": "256Mi"}
    with pytest.raises(ValueError, match="overlap"):
        dataclasses.replace(selected, dedicated_cell_ids=(row.cell_id,))


async def test_selected_cutover_reads_inventory_after_prior_admission_and_promotes_atomically(cell_db: CellDatabase, monkeypatch) -> None:
    from decimal import Decimal

    from cellctl.capacity import NodeObservation, SharedWorkerPolicy
    from cellctl.manifests import ResourceSettings

    cell_id = "aaaaaaaaaaaaaaaa"
    controller = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    admission = await asyncpg.connect(cell_db.dsn(role="substrate_app"))
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    policy = SharedWorkerPolicy(mode="selected", cell_ids=(cell_id,), profile="test",
                                topology_key="topology.kubernetes.io/zone", topology_value="test-zone", occupancy=2,
                                resources=ResourceSettings(cpu_request="1", memory_request="2Gi"), reserve_cpu="0", reserve_memory="0")
    config = dataclasses.replace(_cluster_config(), shared_worker=policy)
    cluster = FakeClusterGateway()
    observation = CapacityObservation(nodes={"worker": NodeObservation(
        name="worker", attachment_limit=16, cpu=Decimal(4), memory=Decimal(8 * 1024**3),
        labels={"exomem.io/shared-profile": "test", policy.topology_key: policy.topology_value},
        ready=True, schedulable=True, pressure=False, taints=(("exomem.io/shared-profile", policy.profile, "NoSchedule"),))})
    cluster.capacity_inputs = lambda **kwargs: observation
    original = db.select_all_rows
    inventoried = []

    async def inventory(connection, **options):
        # The first selected pass must retire every old positive row before
        # obtaining the migration inventory, including a redemption in flight.
        assert await connection.fetchval("SELECT SUM(cell_slots) FROM exomem_cloud_capacity") == 0
        rows = await original(connection, **options)
        inventoried.extend(row.cell_id for row in rows)
        return rows

    try:
        tenant = await insert_tenant(owner, "new-admission")
        await _set_cell_image(cell_db, IMAGE_A)
        now = datetime.now(UTC)
        await db.write_capacity(controller, node="old", cell_slots=10, attachments_used=0, observed_at=now)
        monkeypatch.setattr(db, "select_all_rows", inventory)
        async with admission.transaction():
            await admission.execute("SELECT pg_advisory_xact_lock(hashtext('exomem-cloud-capacity'))")
            await admission.execute("INSERT INTO exomem_cloud_cells (cell_id, tenant_id, desired_state) VALUES ($1, $2, 'stopped')", cell_id, tenant)
            task = asyncio.create_task(reconcile.reconcile_once(controller, cluster, FakeHetznerVolumeProvider(), _secrets_config(), config, now=now))
            await asyncio.sleep(0.05)
            assert not task.done() and not inventoried
        await task
        assert inventoried == [cell_id]
        assert await controller.fetchval("SELECT SUM(cell_slots) FROM exomem_cloud_capacity") == 0
        monkeypatch.setattr(db, "select_all_rows", original)
        promoted = dataclasses.replace(config, shared_worker=dataclasses.replace(policy, mode="all-shared"))
        await reconcile.reconcile_once(controller, cluster, FakeHetznerVolumeProvider(), _secrets_config(), promoted, now=now)
        slots = await controller.fetch("SELECT node, cell_slots FROM exomem_cloud_capacity")
        assert {row["node"]: row["cell_slots"] for row in slots} == {"old": 0, "worker": 2}
    finally:
        await controller.close()
        await admission.close()
        await owner.close()


async def test_provider_outage_cannot_preserve_live_content_keys_or_claim_legacy_expiry(cell_db, monkeypatch):
    """Deletion retires DB and Secret children before an unreachable provider can strand them."""
    await _seed_cell(cell_db, "aaaaaaaaaaaaaaaa", "delete-provider-outage")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    app = await asyncpg.connect(cell_db.dsn(role="substrate_app"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    try:
        await _give_an_old_cells_key(connection)
        await _converged_cell(connection, cluster, now)
        before = (await db.select_all_rows(connection))[0]
        assert before.cell_root_key_wrapped is not None
        await app.execute("UPDATE exomem_cloud_cells SET desired_state='deleted'")
        cluster.admission_confined = False
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
            _secrets_config(), _cluster_config(), now=now)
        retired = (await db.select_all_rows(connection))[0]
        assert retired.cell_root_key_wrapped is retired.backup_key_wrapped is None
        assert retired.last_live_key_destroyed_at is None
        assert any(key[1] == "Secret" for key in cluster.applied)
        cluster.admission_confined = True
        def unavailable(*_args):
            raise OSError("offline")
        monkeypatch.setattr(reconcile, "_staging_s3_client", unavailable)
        for step in range(2):
            await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                _secrets_config(), _cluster_config(), now=now + timedelta(seconds=step))
            current = (await db.select_all_rows(connection))[0]
            assert current.cell_root_key_wrapped is current.backup_key_wrapped is None
            assert current.content_keys_retired_at == now
            assert current.b2_key_wrapped is not None
            assert current.keys_expire_at is current.last_live_key_destroyed_at is None
            assert not any(key[1] == "Secret" for key in cluster.applied)
            cluster.observations["aaaaaaaaaaaaaaaa"] = ClusterObservation()
    finally:
        await app.close()
        await connection.close()


def _retention_sources(observed_at: datetime, **observed_hide: object) -> tuple[dict, ...]:
    """A deployment whose new cells back up to the locked bucket: two provider-enforced windows, and the locked
    bucket's, which counts from the observed hide."""
    return tuple({"kind": kind, "source": f"deployed-{kind}", "starts": starts, "retention_seconds": seconds,
                  "observed_at": observed_at.isoformat(), **({"bucket": "cell_data"} if kind == "object_versions" else {}),
                  **(observed_hide if starts == "observed_hide" else {})}
                 for kind, starts, seconds in (("control_database", "last_live_key", 17),
                                               ("cluster_datastore", "last_live_key", 19),
                                               ("object_versions", "observed_hide", 23)))


@pytest.mark.usefixtures("staging")
async def test_retention_clock_waits_for_workload_drain_and_records_deployed_source_windows(cell_db):
    """Secret retirement alone cannot start retention while a workload can still hold the child key; the sources
    are retained as deployed, and a locked-bucket cell's date waits for the listing of its backups."""
    import json

    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "retention-window")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    app = await asyncpg.connect(cell_db.dsn(role="substrate_app"))
    cluster = FakeClusterGateway()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    sources = _retention_sources(now)
    config = dataclasses.replace(_cluster_config(), key_retention_sources=sources, key_retention_max_age=3600)
    try:
        await db.write_observed(connection, cell_id, {"custody_observation": json.dumps(
            {"volume": "per-cell-key", "retained_old_volume": None})})
        await app.execute("UPDATE exomem_cloud_cells SET desired_state='deleted'")
        cluster.observations[cell_id] = _served(pod_terminating=True, pod_uses_volume=True)
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=now)
        row = (await db.select_all_rows(connection))[0]
        assert row.last_live_key_destroyed_at is row.keys_expire_at is None
        cluster.observations[cell_id] = ClusterObservation()
        drained_at = now + timedelta(seconds=30)
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=drained_at)
        row = (await db.select_all_rows(connection))[0]
        assert row.last_live_key_destroyed_at == drained_at
        assert row.keys_expire_at is None
        assert json.loads(row.key_retention_sources) == list(sources)
    finally:
        await app.close()
        await connection.close()


@pytest.mark.usefixtures("staging")
async def test_a_cell_whose_purge_was_listed_before_its_last_live_key_gets_its_date_at_that_key(cell_db):
    """Defect: the date at the last live key comes from the sources alone, so a cell whose hide an earlier listing
    recorded is left unknown until a later listing happens to run."""
    import json

    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "hide-first", desired_state="deleted")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    now = datetime(2026, 1, 1, tzinfo=UTC)
    hidden = now - timedelta(days=1)
    config = dataclasses.replace(_cluster_config(), key_retention_sources=_retention_sources(now),
                                 key_retention_max_age=3600)
    try:
        await db.write_observed(connection, cell_id, {
            "custody_observation": json.dumps({"volume": "per-cell-key", "retained_volumes": []}),
            "backup_hidden_at": hidden})
        await reconcile.reconcile_once(connection, FakeClusterGateway(), FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=now)
        row = (await db.select_all_rows(connection))[0]
        assert row.keys_expire_at == now + timedelta(seconds=19)
    finally:
        await connection.close()


@pytest.mark.usefixtures("staging")
async def test_a_source_older_than_the_maximum_age_at_the_last_live_key_leaves_the_date_unknown_and_is_marked(cell_db):
    """Defect: a stale source gives a date anyway, or the deletion record does not say which source was stale."""
    import json

    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "stale-source", desired_state="deleted")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    now = datetime(2026, 1, 1, tzinfo=UTC)
    sources = list(_retention_sources(now))
    sources[0] = {**sources[0], "observed_at": (now - timedelta(seconds=3601)).isoformat()}
    config = dataclasses.replace(_cluster_config(), key_retention_sources=tuple(sources), key_retention_max_age=3600)
    try:
        await db.write_observed(connection, cell_id, {
            "custody_observation": json.dumps({"volume": "per-cell-key", "retained_volumes": []}),
            "backup_hidden_at": now - timedelta(days=1)})
        await reconcile.reconcile_once(connection, FakeClusterGateway(), FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=now)
        row = (await db.select_all_rows(connection))[0]
        assert row.last_live_key_destroyed_at == now
        assert row.keys_expire_at is None
        assert [source.get("stale") for source in json.loads(row.key_retention_sources)] == [True, None, None]
    finally:
        await connection.close()


async def test_key_retirement_does_not_delete_a_conflicting_namespaces_child_secret(cell_db):
    """A database deletion must not erase credentials from a namespace that belongs to another cell."""
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "conflicting-namespace", desired_state="deleted")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    secret_key = (namespace_name(cell_id), "Secret", "cell-credentials")
    cluster.applied[secret_key] = {"foreign": True}
    cluster.observations[cell_id] = _served(namespace_cell_label="bbbbbbbbbbbbbbbb")
    try:
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), _cluster_config())
        assert secret_key in cluster.applied
        assert (await db.select_all_rows(connection))[0].cell_root_key_wrapped is None
    finally:
        await connection.close()


@pytest.mark.usefixtures("staging")
async def test_malformed_retention_is_retained_as_unknown_without_stopping_deletion(cell_db):
    import json

    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "unknown-retention", desired_state="deleted")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    sources = tuple({"kind": kind, "source": "policy", "retention_seconds": 0,
                     "observed_at": "unobserved"} for kind in (
                         "control_database", "cluster_datastore", "object_versions"))
    try:
        await db.write_observed(connection, cell_id, {"custody_observation": json.dumps(
            {"volume": "per-cell-key", "retained_volumes": []})})
        await reconcile.reconcile_once(connection, FakeClusterGateway(), FakeHetznerVolumeProvider(),
            _secrets_config(), dataclasses.replace(_cluster_config(), key_retention_sources=sources),
            now=datetime(2026, 1, 1, tzinfo=UTC))
        row = (await db.select_all_rows(connection))[0]
        assert row.observed_state == "deleted" and row.keys_expire_at is None
        assert json.loads(row.key_retention_sources) == list(sources)
    finally:
        await connection.close()


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize("raw", ["[NaN]", "[1e999]"], ids=["nonfinite-constant", "numeric-overflow"])
async def test_nonfinite_retention_input_preserves_raw_evidence_and_completes_deletion(cell_db, monkeypatch, raw):
    import json

    from cellctl import main

    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "raw-retention", desired_state="deleted")
    monkeypatch.setenv("CELLCTL_B2_BUCKET_NAME", "bucket")
    monkeypatch.setenv("CELLCTL_B2_ENDPOINT", "https://s3.example")
    monkeypatch.setenv("CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME", "backup-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_STAGING_BUCKET_NAME", "staging-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_ENDPOINT", "https://s3.cell-data.example")
    monkeypatch.setenv("CELLCTL_KEY_RETENTION_SOURCES", raw)
    config = main.build_cluster_config()
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    try:
        await db.write_observed(connection, cell_id, {"custody_observation": json.dumps(
            {"volume": "per-cell-key", "retained_volumes": []})})
        await reconcile.reconcile_once(connection, FakeClusterGateway(), FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=datetime(2026, 1, 1, tzinfo=UTC))
        row = (await db.select_all_rows(connection))[0]
        assert row.observed_state == "deleted" and row.keys_expire_at is None
        assert json.loads(row.key_retention_sources) == [raw]
    finally:
        await connection.close()


class _PrepareJobFailingGateway(FakeClusterGateway):
    """The deploy tier's Job policy cannot answer: Kyverno or the registry is down, so the apiserver says 500."""

    def __init__(self) -> None:
        super().__init__()
        self.prepare_attempts = 0

    def run_job(self, manifest: dict) -> None:
        from cellctl.manifests import JOB_KIND_LABEL, JOB_KIND_PREPARE

        if manifest["metadata"]["labels"].get(JOB_KIND_LABEL) == JOB_KIND_PREPARE:
            self.prepare_attempts += 1
            raise ApiException(status=500, reason="the Job image policy webhook is unavailable")
        super().run_job(manifest)


async def test_a_prepare_job_the_apiserver_fails_to_answer_stops_the_pass_creating_more_but_not_the_pass(
    cell_db: CellDatabase,
) -> None:
    # Defect: while the Job image verifier is slow, every create waits the webhook's timeout, so one create per
    # waiting node, on every pass, would hold the pass for minutes. The first 5xx stops the pass's prepare Jobs.
    first, second = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    await _seed_cell(cell_db, first, "tenant-a")
    await _seed_cell(cell_db, second, "tenant-b")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _PrepareJobFailingGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge_all(connection, cluster, [first, second], now - timedelta(minutes=5), reconcile.LoopMemory())
        owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
        try:
            await owner.execute("UPDATE exomem_cloud_cells SET last_backup_at = $1", now)
        finally:
            await owner.close()
        await _set_cell_image(cell_db, IMAGE_B)
        for cell_id, node in ((first, "agent-1"), (second, "agent-2")):
            cluster.observations[cell_id] = _observed_from_applied(
                cluster, cell_id, pv_node=node, statefulset_upgrade_window=f"{now.hour} default"
            )

        await _pass(connection, cluster, now)

        assert cluster.prepare_attempts == 1
        rows = {row.cell_id: row for row in await db.select_all_rows(connection)}
        assert rows[first].hold_kind == "upgrade"  # the pass went on to start the owner's upgrade
    finally:
        await connection.close()


class _ProbeErrorsGateway(FakeClusterGateway):
    """The probe answers with the error scripted for a namespace, or admission otherwise."""

    def __init__(self, errors: dict[str, BaseException]) -> None:
        super().__init__()
        self.errors = errors
        self.probed: list[str] = []

    def probe_image_admission(self, namespace: str, image: str) -> None:
        self.probed.append(namespace)
        if namespace in self.errors:
            raise self.errors[namespace]
        super().probe_image_admission(namespace, image)


async def test_the_probe_pass_stops_after_the_first_error_that_is_not_a_refusal() -> None:
    first, second = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
    rows = [_clean_row(first), _clean_row(second)]
    cluster = _ProbeErrorsGateway({
        namespace_name(first): ApiException(status=500, reason="the image policy webhook is unavailable"),
    })

    probed = await reconcile._probe_upgrade_candidates(cluster, rows, {first, second}, IMAGE_B)

    assert probed == set()
    assert cluster.probed == [namespace_name(first)]


@pytest.mark.parametrize(
    "error",
    [
        urllib3.exceptions.MaxRetryError(None, "https://cluster.invalid", None),
        urllib3.exceptions.ReadTimeoutError(None, "/", "read timed out"),
    ],
    ids=["connection", "timeout"],
)
async def test_a_probe_transport_error_defers_the_candidate_instead_of_raising(error) -> None:
    cell_id = "aaaaaaaaaaaaaaaa"
    cluster = _ProbeErrorsGateway({namespace_name(cell_id): error})

    probed = await reconcile._probe_upgrade_candidates(cluster, [_clean_row(cell_id)], {cell_id}, IMAGE_B)

    assert probed == set()
    assert cluster.probed == [namespace_name(cell_id)]


async def test_a_refused_probe_logs_its_cell_status_and_reason(caplog) -> None:
    cell_id = "aaaaaaaaaaaaaaaa"
    cluster = _ProbeErrorsGateway({
        namespace_name(cell_id): ApiException(status=403, reason="refused by the test"),
    })

    with caplog.at_level(logging.ERROR, logger="cellctl"):
        probed = await reconcile._probe_upgrade_candidates(cluster, [_clean_row(cell_id)], {cell_id}, IMAGE_B)

    assert probed == {cell_id}
    assert [record.getMessage() for record in caplog.records] == [
        "cellctl: the image admission probe of cell aaaaaaaaaaaaaaaa was refused: "
        "status=403 reason=refused by the test"
    ]
    assert [record.levelno for record in caplog.records] == [logging.ERROR]


class _ImageProbeOutageGateway(FakeClusterGateway):
    """The StatefulSet image admission webhook cannot answer until `admission_answers` is set."""

    def __init__(self) -> None:
        super().__init__()
        self.probe_attempts = 0
        self.admission_answers = False

    def probe_image_admission(self, namespace: str, image: str) -> None:
        self.probe_attempts += 1
        if not self.admission_answers:
            raise ApiException(status=500, reason="the image policy webhook is unavailable")
        super().probe_image_admission(namespace, image)


async def test_a_candidate_whose_image_probe_does_not_answer_starts_no_upgrade_until_it_answers(
    cell_db: CellDatabase,
) -> None:
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _ImageProbeOutageGateway()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge(connection, cluster, cell_id, now - timedelta(minutes=5))
        owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
        try:
            await owner.execute("UPDATE exomem_cloud_cells SET last_backup_at = $1 WHERE cell_id = $2", now, cell_id)
        finally:
            await owner.close()
        await _set_cell_image(cell_db, IMAGE_B)

        await _pass(connection, cluster, now)

        row = (await db.select_all_rows(connection))[0]
        statefulset = cluster.applied[(namespace_name(cell_id), "StatefulSet", "cell")]
        assert cluster.probe_attempts == 1
        assert row.hold_kind is None
        assert statefulset["spec"]["replicas"] == 1
        assert statefulset["spec"]["template"]["spec"]["containers"][0]["image"] == IMAGE_A
        assert ("apply_statefulset", namespace_name(cell_id), 0) not in cluster.events

        cluster.admission_answers = True
        await _pass(connection, cluster, now + timedelta(seconds=5))

        row = (await db.select_all_rows(connection))[0]
        assert cluster.probe_attempts == 2
        assert row.hold_kind == "upgrade"
    finally:
        await connection.close()


class _AdmissionRefusingGateway(_RefusingGateway):
    """Both the probe and the real target apply refuse the image, as the deploy tier does for an unsigned one."""

    def __init__(self, cell_id: str) -> None:
        super().__init__(cell_id, 403, only_image=IMAGE_B)
        self.probe_attempts = 0

    def probe_image_admission(self, namespace: str, image: str) -> None:
        self.probe_attempts += 1
        raise ApiException(status=403, reason="refused by the test")


async def test_a_refused_image_probe_still_reaches_the_existing_target_rejected_path(
    cell_db: CellDatabase,
) -> None:
    cell_id = "aaaaaaaaaaaaaaaa"
    await _seed_cell(cell_db, cell_id, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = _AdmissionRefusingGateway(cell_id)
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    try:
        await _converge(connection, cluster, cell_id, now - timedelta(minutes=5))
        await _set_cell_image(cell_db, IMAGE_B)
        now = await _drive_to_first_target_apply(connection, cluster, cell_id, now)
        assert cluster.probe_attempts == 1

        cluster.armed = True
        await _pass(connection, cluster, now)

        rollout = await db.read_rollout(connection)
        row = (await db.select_all_rows(connection))[0]
        assert (rollout.paused, rollout.error_code, row.last_error_code) == (True, "TARGET_REJECTED", "TARGET_REJECTED")
        statefulset = cluster.applied[(namespace_name(cell_id), "StatefulSet", "cell")]
        assert statefulset["spec"]["template"]["spec"]["containers"][0]["image"] == IMAGE_A
        assert statefulset["spec"]["replicas"] == 1
    finally:
        await connection.close()
