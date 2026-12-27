"""hosted-tenant-cell: a cell migrates to the vault store, or rolls back, only inside an upgrade hold that pinned
the action at its start and recorded a tagged restore point. cell-init alone receives the key, and only while
both annotations stand."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import asyncpg
import pytest
from kubernetes.client.rest import ApiException

from cellctl import reconcile
from cellctl.decide import ReconcileConfig, decide
from cellctl.manifests import (
    BACKUP_JOB_NAME,
    CELL_CONTAINER_NAME,
    INIT_CONTAINER_NAME,
    STORE_MIGRATION_ANNOTATION,
    STORE_RESTORE_POINT_ANNOTATION,
    namespace_name,
    render_cell_manifests,
)
from cellctl.state import CellRow, ClusterObservation, RolloutRow
from cellctl.storage.fake_hetzner import FakeHetznerVolumeProvider

from .conftest import CellDatabase
from .test_local_storage import LOCAL, MIGRATING, _bound, _row
from .test_manifests import _spec
from .test_reconcile import (
    FakeClusterGateway,
    _cluster_config,
    _observed_from_applied,
    _secrets_config,
    _seed_cell,
)

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
STARTED = NOW - timedelta(minutes=3)
IMAGE_A = "registry.example/cell@sha256:" + "a" * 64
IMAGE_B = "registry.example/cell@sha256:" + "b" * 64
POINT = "c" * 64
CELL = "aaaaaaaaaaaaaaaa"
OTHER = "bbbbbbbbbbbbbbbb"
CONFIG = ReconcileConfig()


def readiness(mode: str) -> bytes:
    return json.dumps({"status": "ready", "vault_store": {"mode": mode, "last_outcome": None}}).encode()


def secret_data(manifests: list[dict]) -> dict[str, str]:
    secret = next(m for m in manifests if m["kind"] == "Secret" and m["metadata"]["name"] == "cell-credentials")
    return {key: base64.b64decode(value).decode() for key, value in secret["data"].items()}


def statefulset(manifests: list[dict]) -> dict:
    return next(m for m in manifests if m["kind"] == "StatefulSet")


def rendered(decision) -> list[dict]:
    """The manifests a pass renders for a decision, as reconcile.py builds the spec from it."""
    return render_cell_manifests(_spec(
        image=decision.image, replicas=decision.replicas, hold_kind=decision.hold_kind,
        hold_started_at=decision.hold_started_at.isoformat() if decision.hold_started_at else None,
        store_migration=decision.store_migration, store_restore_point=decision.store_restore_point))


def restic_hold(**overrides) -> ClusterObservation:
    """A restic-path upgrade hold that pinned `migrate`."""
    fields = dict(
        namespace_exists=True, namespace_cell_label=CELL, statefulset_exists=True, statefulset_image=IMAGE_A,
        statefulset_replicas=0, statefulset_hold_kind="upgrade", statefulset_hold_started_at=STARTED,
        statefulset_previous_image=IMAGE_A, statefulset_upgrade_target=IMAGE_B,
        statefulset_store_migration="migrate",
    )
    fields.update(overrides)
    return ClusterObservation(**fields)


def step(observation: ClusterObservation, *, now: datetime = NOW, rollout: RolloutRow | None = None, **kwargs):
    held = CellRow(cell_id=CELL, tenant_id="00000000-0000-0000-0000-000000000001", storage_gib=10,
                   rollout_priority=1, desired_state="running", desired_image=None, generation=1,
                   observed_image=IMAGE_A, hold_kind="upgrade", hold_started_at=STARTED)
    return decide(held, rollout or RolloutRow(), observation, now=now, cell_image=IMAGE_B, start_upgrade=False,
                  config=CONFIG, **kwargs)


# --- Admission, pinned at the hold start --------------------------------------------------------------------


def store_config(**changes) -> reconcile.ClusterConfig:
    return dataclasses.replace(_cluster_config(), store_backup_checks=True, **changes)


async def pins(config: reconcile.ClusterConfig, answers: dict[str, bytes], attempts=None) -> dict[str, str]:
    cluster = FakeClusterGateway()
    cluster.readiness = answers
    observations = {cell: ClusterObservation(ready_pod_ip="10.42.0.9") for cell in answers}
    return await reconcile._store_migration_pins(cluster, config, observations, set(answers),
                                                 attempts=attempts or {})


async def test_only_listed_cells_pin_migrate() -> None:
    config = store_config(store_migration_cell_ids=(CELL,))
    assert await pins(config, {CELL: readiness("file"), OTHER: readiness("file")}) == {CELL: "migrate"}


@pytest.mark.parametrize("changes", [{"store_migration_cell_ids": (CELL,)}, {"store_creation_images": (IMAGE_B,)}])
def test_a_store_needs_the_backup_checks(changes) -> None:
    """Defect: a cell moves to a store whose backups nobody checks. The way back needs no check."""
    with pytest.raises(ValueError, match="store backup checks"):
        dataclasses.replace(_cluster_config(), **changes)
    dataclasses.replace(_cluster_config(), store_migration_rollback_cell_ids=(CELL,))


def test_the_fleet_default_stays_off() -> None:
    with pytest.raises(ValueError) as refused:
        dataclasses.replace(_cluster_config(), store_migration_fleet_default=True)
    assert "fleet default stays false" in str(refused.value)


async def test_a_listed_rollback_cell_pins_rollback_and_never_migrate() -> None:
    config = store_config(store_migration_cell_ids=(CELL, OTHER),
                          store_migration_rollback_cell_ids=(CELL, OTHER))
    assert await pins(config, {CELL: readiness("store"), OTHER: readiness("file")}) == {CELL: "rollback"}


@pytest.mark.parametrize("answer", [b"not json", json.dumps({"vault_store": {"mode": "interrupted"}}).encode(), None])
async def test_an_unknown_mode_pins_nothing(answer: bytes | None) -> None:
    cluster = FakeClusterGateway()
    cluster.readiness = {CELL: answer} if answer is not None else {}
    config = store_config(store_migration_cell_ids=(CELL,))
    observations = {CELL: ClusterObservation(ready_pod_ip="10.42.0.9")}
    assert await reconcile._store_migration_pins(cluster, config, observations, {CELL}, attempts={}) == {}


def test_the_hold_start_pins_the_action_and_renders_no_key_before_a_restore_point() -> None:
    serving = CellRow(cell_id=CELL, tenant_id="00000000-0000-0000-0000-000000000001", storage_gib=10,
                      rollout_priority=1, desired_state="running", desired_image=None, generation=1,
                      observed_image=IMAGE_A, ready=True)
    start = decide(serving, RolloutRow(last_good_image=IMAGE_A),
                   ClusterObservation(statefulset_image=IMAGE_A, statefulset_replicas=1, pod_ready=True),
                   now=NOW, cell_image=IMAGE_B, start_upgrade=True, config=CONFIG, store_migration="migrate")
    assert (start.hold_kind, start.store_migration, start.store_restore_point) == ("upgrade", "migrate", None)
    manifests = rendered(start)
    assert statefulset(manifests)["metadata"]["annotations"][STORE_MIGRATION_ANNOTATION] == "migrate"
    assert "store-migration" not in secret_data(manifests)


async def test_the_census_counts_serving_cells_by_mode_and_last_outcome(caplog: pytest.LogCaptureFixture) -> None:
    cluster = FakeClusterGateway()
    third = "cccccccccccccccc"
    cluster.readiness = {
        CELL: readiness("file"),
        OTHER: json.dumps({"vault_store": {"mode": "store", "last_outcome": "STORE_MIGRATED"}}).encode(),
    }
    rows = [CellRow(cell_id=cell, tenant_id="00000000-0000-0000-0000-000000000001", storage_gib=10,
                    rollout_priority=1, desired_state="running", desired_image=None, generation=1)
            for cell in (CELL, OTHER, third)]
    observations = {CELL: ClusterObservation(ready_pod_ip="10.42.0.9"),
                    OTHER: ClusterObservation(ready_pod_ip="10.42.0.10"), third: ClusterObservation()}
    memory = reconcile.LoopMemory()
    with caplog.at_level("INFO", logger="cellctl"):
        await reconcile._vault_store_census(cluster, rows, observations, NOW, memory)
    assert memory.vault_store_states == {CELL: ("file", "none"), OTHER: ("store", "STORE_MIGRATED")}
    census = [record.getMessage() for record in caplog.records if "census" in record.getMessage()]
    assert len(census) == 1
    assert "1 file, 1 store, 1 unread" in census[0] and "STORE_MIGRATED 1" in census[0]

    # The same answers an interval later change nothing, so nothing more is logged.
    caplog.clear()
    with caplog.at_level("INFO", logger="cellctl"):
        await reconcile._vault_store_census(cluster, rows, observations, NOW + timedelta(minutes=10), memory)
    assert caplog.records == []


async def test_the_census_names_the_reference_that_a_retry_needs(caplog: pytest.LogCaptureFixture) -> None:
    """Defect: no log or runbook tells the operator the reference, so a failed cell cannot be named for a retry."""
    own, attempt = "e" * 64, open_attempt()
    failed = json.dumps({"vault_store": {"mode": "file", "last_outcome": "CELL_STORE_INTERRUPTED",
                                         "retry_after": own}}).encode()
    observations = {CELL: ClusterObservation(ready_pod_ip="10.42.0.9")}
    memory = reconcile.LoopMemory()

    async def logged(answer: bytes, **row) -> list[str]:
        caplog.clear()
        with caplog.at_level("INFO", logger="cellctl"):
            await reconcile._vault_store_census(FakeClusterGateway(), [dataclasses.replace(fresh(), **row)],
                                                observations, NOW, memory, answers={CELL: answer})
        return [record.getMessage() for record in caplog.records if f"cell {CELL}" in record.getMessage()]

    first, = await logged(failed)
    assert f"retry reference {own}" in first
    assert await logged(failed) == []
    # The next attempt ends with the same outcome under a new reference: the row holds the newest one.
    second, = await logged(failed, custody_observation=json.dumps({"store_attempt": attempt}))
    assert f"retry reference {attempt['retry_after']}" in second
    settled, = await logged(json.dumps({"vault_store": {"mode": "store", "last_outcome": "CELL_STORE_MIGRATED"}}).encode())
    assert "retry reference none" in settled


async def test_the_census_counts_the_recall_reads_answers_and_sends_no_request_of_its_own() -> None:
    """Defect: the census reads every serving cell's readiness a second time in a pass whose recall read already
    holds the answers."""
    cluster = FakeClusterGateway()
    requests: list[dict[str, str]] = []
    cluster.read_cell_readiness = lambda addresses: requests.append(addresses) or {}
    rows = [CellRow(cell_id=CELL, tenant_id="00000000-0000-0000-0000-000000000001", storage_gib=10,
                    rollout_priority=1, desired_state="running", desired_image=None, generation=1)]
    observations = {CELL: ClusterObservation(ready_pod_ip="10.42.0.9")}
    memory = reconcile.LoopMemory()

    await reconcile._vault_store_census(cluster, rows, observations, NOW, memory, answers={CELL: readiness("store")})

    assert memory.vault_store_states == {CELL: ("store", "none")}
    assert requests == []


# --- The key -------------------------------------------------------------------------------------------------


def test_only_cell_init_reads_the_key_and_it_renders_only_with_both_annotations() -> None:
    manifests = render_cell_manifests(_spec(hold_kind="upgrade", hold_started_at=STARTED.isoformat(),
                                            store_migration="migrate", store_restore_point=POINT))
    assert secret_data(manifests)["store-migration"] == f"migrate:{POINT}"
    pod = statefulset(manifests)["spec"]["template"]["spec"]
    readers = [container["name"] for container in pod["initContainers"] + pod["containers"]
               for entry in container.get("env", [])
               if entry.get("valueFrom", {}).get("secretKeyRef", {}).get("key") == "store-migration"]
    assert readers == [INIT_CONTAINER_NAME]
    assert CELL_CONTAINER_NAME not in readers
    for alone in ({"store_migration": "migrate"}, {"store_restore_point": POINT}):
        partial = render_cell_manifests(_spec(hold_kind="upgrade", hold_started_at=STARTED.isoformat(), **alone))
        assert "store-migration" not in secret_data(partial)


def test_cell_init_runs_at_serving_size() -> None:
    pod = statefulset(render_cell_manifests(_spec()))["spec"]["template"]["spec"]
    assert pod["initContainers"][0]["resources"] == pod["containers"][0]["resources"]


# --- Restore point and fallback on the restic path -------------------------------------------------------------


def test_an_admitted_hold_backs_up_with_restore_point_and_records_its_id() -> None:
    backing_up = step(restic_hold())
    assert (backing_up.run_backup_job, backing_up.store_migration) == (True, "migrate")
    spec = _spec(hold_kind="upgrade", store_migration=backing_up.store_migration)
    assert reconcile._backup_source(backing_up, spec, "daily") == {"retention": "restore-point"}

    recorded = step(restic_hold(backup_job_succeeded=True, backup_job_snapshot_id=POINT,
                                backup_job_retention="restore-point"))
    assert (recorded.pre_upgrade_snapshot, recorded.store_restore_point) == (POINT, POINT)
    assert secret_data(rendered(recorded))["store-migration"] == f"migrate:{POINT}"


def test_a_fallback_none_backup_writes_no_restore_point_and_its_hold_renders_no_key() -> None:
    failed = step(restic_hold(backup_job_failed=True, backup_job_retention="restore-point"))
    assert (failed.store_migration, failed.store_restore_point, failed.delete_backup_job) == (None, None, True)
    assert failed.hold_kind == "upgrade" and failed.row_updates.get("last_error_code") is None

    # The next pass, admission dropped, runs the ordinary backup.
    retry = step(restic_hold(statefulset_store_migration=None))
    assert retry.run_backup_job is True
    assert reconcile._backup_source(retry, _spec(hold_kind="upgrade"), "daily") == {"retention": "none"}

    recorded = step(restic_hold(statefulset_store_migration=None, backup_job_succeeded=True,
                                backup_job_snapshot_id=POINT, backup_job_retention="none"))
    assert (recorded.pre_upgrade_snapshot, recorded.store_restore_point) == (POINT, None)
    applying = step(restic_hold(statefulset_store_migration=None, statefulset_pre_upgrade_snapshot=POINT))
    assert applying.image == IMAGE_B
    manifests = rendered(applying)
    assert STORE_RESTORE_POINT_ANNOTATION not in statefulset(manifests)["metadata"]["annotations"]
    assert "store-migration" not in secret_data(manifests)


def test_the_restore_hold_after_a_readiness_miss_carries_no_admission_and_renders_no_key() -> None:
    missed = step(restic_hold(
        statefulset_image=IMAGE_B, statefulset_replicas=1, statefulset_pre_upgrade_snapshot=POINT,
        statefulset_store_restore_point=POINT,
        statefulset_target_applied_at=NOW - CONFIG.upgrade_ready_deadline - timedelta(minutes=1)))
    assert (missed.hold_kind, missed.pre_upgrade_snapshot) == ("restore", POINT)
    assert (missed.store_migration, missed.store_restore_point) == (None, None)
    manifests = rendered(missed)
    annotations = statefulset(manifests)["metadata"]["annotations"]
    assert STORE_MIGRATION_ANNOTATION not in annotations and STORE_RESTORE_POINT_ANNOTATION not in annotations
    assert "store-migration" not in secret_data(manifests)


@pytest.mark.parametrize("exit_observation", [
    # Ready on the target.
    dict(statefulset_image=IMAGE_B, statefulset_replicas=1, statefulset_pre_upgrade_snapshot=POINT,
         statefulset_store_restore_point=POINT, statefulset_target_applied_at=NOW, pod_ready=True),
    # Never applied within the stall bound.
    dict(statefulset_hold_started_at=NOW - CONFIG.upgrade_stall_bound - timedelta(minutes=1),
         statefulset_pre_upgrade_snapshot=POINT, statefulset_store_restore_point=POINT),
    # The backup ran out of time.
    dict(statefulset_hold_started_at=NOW - CONFIG.backup_deadline - timedelta(minutes=1)),
], ids=["ready", "stalled", "backup-deadline"])
def test_every_hold_exit_drops_the_key(exit_observation: dict) -> None:
    ended = step(restic_hold(**exit_observation))
    assert ended.hold_kind is None
    assert (ended.store_migration, ended.store_restore_point) == (None, None)
    assert "store-migration" not in secret_data(rendered(ended))


def test_an_exit_that_first_removes_its_snapshot_drops_the_key_at_once() -> None:
    cleanup = step(restic_hold(statefulset_pre_upgrade_snapshot=POINT, statefulset_store_restore_point=POINT,
                               snapshot_exists=True), rollout=RolloutRow(paused=True))
    assert (cleanup.hold_kind, cleanup.delete_snapshot_backup) == ("upgrade", True)
    assert (cleanup.store_migration, cleanup.store_restore_point) == (None, None)


# --- Local snapshot cells -------------------------------------------------------------------------------------


VOL = "cell-snapshot-local"


def local_hold(**overrides) -> ClusterObservation:
    return _bound(LOCAL.class_name, statefulset_row_generation=1, pv_node="agent-1", **{
        "statefulset_hold_started_at": STARTED, "statefulset_hold_kind": "upgrade",
        "statefulset_upgrade_target": IMAGE_B, "statefulset_previous_image": IMAGE_A, "statefulset_image": IMAGE_A,
        "statefulset_replicas": 0, "statefulset_pre_upgrade_volume_snapshot": VOL, "snapshot_exists": True,
        "snapshot_ready": True, "statefulset_store_migration": "migrate", **overrides})


def local_step(observation: ClusterObservation, now: datetime = NOW):
    return decide(_row(hold_kind="upgrade", hold_started_at=STARTED), RolloutRow(), observation, now=now,
                  cell_image=IMAGE_B, start_upgrade=False, storage=MIGRATING)


def test_a_local_hold_applies_the_target_only_after_the_restore_point_id() -> None:
    cloning = local_step(local_hold())
    assert (cloning.image, cloning.replicas, cloning.create_clone, cloning.target_applied_at) == (
        IMAGE_A, 0, True, None)
    backing_up = local_step(local_hold(clone_exists=True, clone_bound=True))
    assert (backing_up.image, backing_up.run_backup_job) == (IMAGE_A, True)
    spec = _spec(hold_kind="upgrade", pre_upgrade_volume_snapshot=VOL, store_migration="migrate")
    assert reconcile._backup_source(backing_up, spec, "daily")["retention"] == "restore-point"

    recorded = local_step(local_hold(clone_exists=True, clone_bound=True, backup_job_succeeded=True,
                                     backup_job_snapshot_id=POINT, backup_job_retention="restore-point"))
    assert (recorded.image, recorded.replicas, recorded.target_applied_at) == (IMAGE_A, 0, None)
    assert (recorded.store_migration, recorded.store_restore_point) == ("migrate", POINT)
    assert secret_data(rendered(recorded))["store-migration"] == f"migrate:{POINT}"

    applying = local_step(local_hold(clone_exists=True, clone_bound=True, backup_job_succeeded=True,
                                     backup_job_snapshot_id=POINT, backup_job_retention="restore-point",
                                     statefulset_pre_upgrade_snapshot=POINT, statefulset_store_restore_point=POINT))
    assert (applying.image, applying.replicas, applying.target_applied_at) == (IMAGE_B, 1, NOW)
    assert (applying.store_migration, applying.store_restore_point) == ("migrate", POINT)


def test_a_local_hold_whose_restore_point_failed_applies_the_target_without_the_key() -> None:
    failed = local_step(local_hold(clone_exists=True, clone_bound=True, backup_job_failed=True,
                                   backup_job_retention="restore-point"))
    assert (failed.image, failed.replicas, failed.target_applied_at) == (IMAGE_B, 1, NOW)
    assert (failed.store_migration, failed.store_restore_point) == (None, None)


# --- One cell through cellctl's pass ------------------------------------------------------------------------


class RestorePointRefusingGateway(FakeClusterGateway):
    """Admission whose floor predates restore points: it refuses a backup Job with that retention."""

    def run_job(self, manifest: dict) -> None:
        if "restore-point" in json.dumps(manifest["spec"]["template"]["spec"]["containers"][0].get("command", [])):
            raise ApiException(status=422, reason="refused by the test")
        super().run_job(manifest)


async def upgrade_walk(cell_db: CellDatabase, cluster: FakeClusterGateway, config: reconcile.ClusterConfig):
    """Converge one cell on IMAGE_A in file mode, then let cell_image move to IMAGE_B and start its upgrade.
    Returns the connection and the next pass's time; the hold has started and its backup Job is rendered."""
    await _seed_cell(cell_db, CELL, "tenant-a")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    secrets, provider, now = _secrets_config(), FakeHetznerVolumeProvider(), NOW

    async def run() -> None:
        await reconcile.reconcile_once(connection, cluster, provider, secrets, config, now=now)

    await run()
    cluster.observations[CELL] = _observed_from_applied(cluster, CELL, ready_pod_ip="10.42.0.9")
    await run()
    cluster.readiness[CELL] = readiness("file")
    owner = await asyncpg.connect(cell_db.dsn(role="substrate_owner"))
    try:
        await owner.execute("UPDATE exomem_cloud_cells SET last_backup_at = $1 WHERE cell_id = $2", now, CELL)
        await owner.execute("UPDATE exomem_cloud_settings SET value = to_jsonb($1::text) WHERE key = 'cell_image'",
                            IMAGE_B)
    finally:
        await owner.close()
    for _ in range(3):  # the hold starts, the StatefulSet applies it, the backup Job runs
        now += timedelta(seconds=5)
        await run()
        cluster.observations[CELL] = _observed_from_applied(cluster, CELL, pod_exists=False, pod_uses_volume=False,
                                                            pod_ready=False)
    return connection, run, now


async def stored_attempt(connection) -> dict | None:
    custody = await connection.fetchval("SELECT custody_observation FROM exomem_cloud_cells WHERE cell_id = $1", CELL)
    return json.loads(custody or "{}").get("store_attempt")


def applied_state(cluster: FakeClusterGateway) -> tuple[dict[str, str], dict[str, str], list[str]]:
    namespace = namespace_name(CELL)
    annotations = cluster.applied[(namespace, "StatefulSet", "cell")]["metadata"]["annotations"]
    data = cluster.applied[(namespace, "Secret", "cell-credentials")]["data"]
    secret = {key: base64.b64decode(value).decode() for key, value in data.items()}
    retentions = [job["spec"]["template"]["spec"]["containers"][0]["command"][-3] for job in cluster.jobs
                  if job["metadata"]["name"].startswith(BACKUP_JOB_NAME)]
    return annotations, secret, retentions


async def test_a_listed_cell_gets_the_migrate_key_only_inside_a_hold_with_a_restore_point(cell_db: CellDatabase):
    cluster = FakeClusterGateway()
    config = store_config(store_migration_cell_ids=(CELL,))
    connection, run, _now = await upgrade_walk(cell_db, cluster, config)
    try:
        annotations, secret, retentions = applied_state(cluster)
        assert annotations[STORE_MIGRATION_ANNOTATION] == "migrate"
        assert STORE_RESTORE_POINT_ANNOTATION not in annotations and "store-migration" not in secret
        assert set(retentions) == {"restore-point"}

        cluster.observations[CELL] = _observed_from_applied(
            cluster, CELL, pod_exists=False, pod_uses_volume=False, pod_ready=False, backup_job_succeeded=True,
            backup_job_snapshot_id=POINT, backup_job_retention="restore-point")
        await run()
        annotations, secret, _ = applied_state(cluster)
        assert annotations[STORE_RESTORE_POINT_ANNOTATION] == POINT
        assert secret["store-migration"] == f"migrate:{POINT}"
        assert await stored_attempt(connection) is None, "no pod has run the key yet"
        cluster.observations[CELL] = _observed_from_applied(cluster, CELL, pod_exists=False, pod_uses_volume=False,
                                                            pod_ready=False)
        await run()
        assert cluster.applied[(namespace_name(CELL), "StatefulSet", "cell")]["spec"]["replicas"] == 1
        assert await stored_attempt(connection) == open_attempt()
    finally:
        await connection.close()


async def test_an_unlisted_cell_gets_neither_annotation_nor_key(cell_db: CellDatabase):
    cluster = FakeClusterGateway()
    connection, run, _now = await upgrade_walk(cell_db, cluster, _cluster_config())
    try:
        cluster.observations[CELL] = _observed_from_applied(
            cluster, CELL, pod_exists=False, pod_uses_volume=False, pod_ready=False, backup_job_succeeded=True,
            backup_job_snapshot_id=POINT, backup_job_retention="none")
        await run()
        annotations, secret, retentions = applied_state(cluster)
        assert STORE_MIGRATION_ANNOTATION not in annotations and STORE_RESTORE_POINT_ANNOTATION not in annotations
        assert "store-migration" not in secret
        assert set(retentions) == {"none"}
    finally:
        await connection.close()


async def test_a_refused_restore_point_backup_falls_back_to_none_and_drops_the_admission(cell_db: CellDatabase):
    cluster = RestorePointRefusingGateway()
    config = store_config(store_migration_cell_ids=(CELL,))
    connection, run, _now = await upgrade_walk(cell_db, cluster, config)
    try:
        annotations, secret, retentions = applied_state(cluster)
        assert STORE_MIGRATION_ANNOTATION not in annotations and "store-migration" not in secret
        assert set(retentions) == {"none"}
        assert ("patch_annotations", namespace_name(CELL), {STORE_MIGRATION_ANNOTATION: None}) in cluster.events
    finally:
        await connection.close()


@pytest.mark.parametrize("outcome", ["CELL_STORE_SPACE_SHORT", "CELL_STORE_INTERRUPTED", "unknown", "OTHER_REFUSAL", 9])
async def test_a_failure_never_buys_another_restore_point_by_itself(outcome) -> None:
    config = store_config(store_migration_cell_ids=(CELL,))
    answer = json.dumps({"vault_store": {"mode": "file", "last_outcome": outcome}}).encode()
    assert await pins(config, {CELL: answer}) == {}


async def test_the_operator_can_retry_only_the_named_failure() -> None:
    config = store_config(store_migration_cell_ids=(CELL, OTHER),
                          store_migration_retry_after={CELL: POINT})

    def failure(ref):
        return json.dumps({"vault_store": {"mode": "file", "last_outcome": "CELL_STORE_INTERRUPTED",
                                           "retry_after": ref}}).encode()

    assert await pins(config, {CELL: failure(POINT), OTHER: failure(POINT)}) == {CELL: f"migrate:{POINT}"}
    assert await pins(config, {CELL: failure("d" * 64)}) == {}
    assert await pins(config, {CELL: readiness("file")}) == {}
    decision = step(restic_hold(statefulset_store_migration=f"migrate:{POINT}", backup_job_succeeded=True,
                                backup_job_snapshot_id="a" * 64, backup_job_retention="restore-point"))
    assert secret_data(rendered(decision))["store-migration"] == f"migrate:{POINT}:" + "a" * 64


# --- The row's own record of an open attempt -----------------------------------------------------------------


def open_attempt(action: str = "migrate", point: str = POINT) -> dict:
    return {"action": action, "retry_after": hashlib.sha256(f"cell-store-retry:{point}".encode()).hexdigest()}


async def test_a_cell_on_a_new_volume_needs_the_operators_word_for_its_open_attempt() -> None:
    """Defect: a relocated cell lost its own record, reports no outcome and gets a second attempt by itself."""
    config = store_config(store_migration_cell_ids=(CELL,))
    attempt, answers = open_attempt(), {CELL: readiness("file")}
    assert await pins(config, answers) == {CELL: "migrate"}
    assert await pins(config, answers, {CELL: attempt}) == {}
    wrong = dataclasses.replace(config, store_migration_retry_after={CELL: "d" * 64})
    assert await pins(wrong, answers, {CELL: attempt}) == {}
    # The cell has no record, so its cell-init would refuse a reference: the operator's word stays here.
    named = dataclasses.replace(config, store_migration_retry_after={CELL: attempt["retry_after"]})
    assert await pins(named, answers, {CELL: attempt}) == {CELL: "migrate"}


async def test_a_retry_names_the_newest_attempt_and_the_key_names_the_cells_own() -> None:
    """Defect: the second attempt never reached the cell, and the word for the first one starts a third."""
    own, attempt = "e" * 64, open_attempt()
    answers = {CELL: json.dumps({"vault_store": {"mode": "file", "last_outcome": "CELL_STORE_INTERRUPTED",
                                                 "retry_after": own}}).encode()}
    config = store_config(store_migration_cell_ids=(CELL,))
    first = dataclasses.replace(config, store_migration_retry_after={CELL: own})
    assert await pins(first, answers, {CELL: attempt}) == {}
    newest = dataclasses.replace(config, store_migration_retry_after={CELL: attempt["retry_after"]})
    assert await pins(newest, answers, {CELL: attempt}) == {CELL: f"migrate:{own}"}


@pytest.mark.parametrize(("action", "before", "after"), [("migrate", "file", "store"), ("rollback", "store", "file")])
def test_only_the_mode_that_the_attempt_asked_for_closes_it(action, before, after) -> None:
    row, attempt, memory = fresh(), open_attempt(action), reconcile.LoopMemory()
    held, serving = restic_hold(), ClusterObservation(statefulset_exists=True)
    memory.vault_store_states[CELL] = (after, "none")
    assert reconcile._open_store_attempt(row, held, attempt, memory) == attempt
    assert reconcile._open_store_attempt(row, serving, attempt, memory) == attempt, "a read from before the end counted"
    memory.vault_store_states[CELL] = (before, "CELL_STORE_INTERRUPTED")
    assert reconcile._open_store_attempt(row, serving, attempt, memory) == attempt
    memory.vault_store_states[CELL] = (after, "none")
    assert reconcile._open_store_attempt(row, serving, attempt, memory) is None


async def test_a_restored_mode_is_distinct_from_a_failed_conversion() -> None:
    config = store_config(store_migration_cell_ids=(CELL,))
    answer = json.dumps({"vault_store": {"mode": "file", "last_outcome": "CELL_STORE_MIGRATED"}}).encode()
    assert await pins(config, {CELL: answer}) == {CELL: "migrate"}


async def test_a_used_retry_entry_does_not_block_the_next_action() -> None:
    """Defect: the entry of a retry that succeeded silently blocks the rollback the operator asks for next."""
    leftover = {CELL: POINT}
    back = store_config(store_migration_rollback_cell_ids=(CELL,), store_migration_retry_after=leftover)
    migrated = json.dumps({"vault_store": {"mode": "store", "last_outcome": "CELL_STORE_MIGRATED"}}).encode()
    assert await pins(back, {CELL: migrated}) == {CELL: "rollback"}
    # An open attempt still needs its own reference, whatever the cell last reported.
    assert await pins(back, {CELL: migrated}, {CELL: open_attempt("rollback")}) == {}


def fresh() -> CellRow:
    return CellRow(cell_id=CELL, tenant_id="00000000-0000-0000-0000-000000000001", storage_gib=10,
                   rollout_priority=1, desired_state="running", desired_image=None, generation=1)


def creation(row, rollout, observed, previous=None, images=(IMAGE_B,)):
    record = reconcile._creation_record(row, observed, previous or {}, images)
    decision = decide(row, rollout, observed, now=NOW, cell_image=IMAGE_B, start_upgrade=False, config=CONFIG)
    return reconcile._creation_decision(decision, record, observed, images), {"store_creation": record}


@pytest.mark.parametrize("pinned", [None, IMAGE_A])
def test_store_creation_waits_for_a_capable_image_even_while_paused(pinned) -> None:
    row = dataclasses.replace(fresh(), desired_image=pinned)
    stopped, record = creation(row, RolloutRow(paused=True, last_good_image=IMAGE_A), ClusterObservation())
    assert not stopped.apply_manifests and stopped.row_updates["last_error_code"] == "STORE_CREATION_IMAGE_REQUIRED"
    first, _ = creation(fresh(), RolloutRow(paused=True, last_good_image=IMAGE_B), ClusterObservation(), record)
    assert first.image == IMAGE_B and first.replicas == 0 and not first.store_create


def test_store_creation_survives_restart_and_consumes_only_the_original_claim() -> None:
    row = fresh()
    rollout = RolloutRow()
    first, journal = creation(row, rollout, ClusterObservation())
    assert first.replicas == 0 and not first.store_create
    claim = ClusterObservation(namespace_exists=True, namespace_cell_label=CELL, pvc_exists=True, pvc_uid="first",
                               statefulset_exists=True, statefulset_image=IMAGE_B, statefulset_replicas=0)
    start, persisted = creation(row, rollout, claim, json.loads(json.dumps(journal)))
    assert start.store_create and start.replicas == 1
    assert creation(row, rollout, claim, persisted)[0].store_create
    for uid in (None, "replacement"):
        blocked, _ = creation(row, rollout, dataclasses.replace(claim, pvc_uid=uid), persisted)
        assert not blocked.apply_manifests and blocked.row_updates["last_error_code"] == "STORE_CREATION_CLAIM_CHANGED"
    complete, consumed = creation(row, rollout, dataclasses.replace(claim, pod_init_completed=True), persisted)
    assert not complete.store_create
    assert not creation(row, rollout, claim, consumed)[0].store_create
    rerun = dataclasses.replace(claim, init_rerun=True)
    assert not creation(row, rollout, rerun, persisted)[0].store_create


def test_store_creation_never_recruits_an_old_cell_or_a_restore() -> None:
    row = fresh()
    plain, empty = creation(row, RolloutRow(), ClusterObservation(), images=())
    assert plain.replicas == 1 and not plain.store_create and empty["store_creation"] is None
    for history in (dict(observed_image=IMAGE_A), dict(last_backup_snapshot=POINT), dict(volume_id="old"),
                    dict(hold_kind="restore"), dict(observed_storage_pvc_uid="old")):
        old = dataclasses.replace(row, **history)
        assert reconcile._creation_record(old, ClusterObservation(), {}, (IMAGE_B,)) is None
    assert reconcile._creation_record(row, ClusterObservation(pvc_exists=True), {}, (IMAGE_B,)) is None
    assert reconcile._creation_record(row, ClusterObservation(), {"retained_volumes": [{}]}, (IMAGE_B,)) is None
    with pytest.raises(ValueError, match="immutable"):
        dataclasses.replace(_cluster_config(), store_creation_images=("registry.example/cell:latest",))


def test_store_creation_key_is_only_for_init_and_consumption_keeps_the_template() -> None:
    spec = _spec(image=IMAGE_B, store_create=True, store_create_ref=True)
    first = render_cell_manifests(spec)
    later = render_cell_manifests(dataclasses.replace(spec, store_create=False))
    assert secret_data(first)["store-create"] == "1"
    assert "store-create" not in secret_data(later)
    template = statefulset(first)["spec"]["template"]
    assert template == statefulset(later)["spec"]["template"]
    pod = template["spec"]
    for container in pod["initContainers"] + pod["containers"]:
        refs = [e for e in container.get("env", []) if e["name"].endswith("_CLOUD_STORE_CREATE")]
        if container["name"] == INIT_CONTAINER_NAME:
            assert refs == [{"name": spec.env_name("EXOMEM_CLOUD_STORE_CREATE"), "valueFrom": {
                "secretKeyRef": {"key": "store-create", "name": spec.secret_name, "optional": True}}}]
        else:
            assert not refs
    with pytest.raises(ValueError, match="first start"):
        render_cell_manifests(dataclasses.replace(spec, hold_kind="upgrade"))


@pytest.mark.parametrize("local", [False, True])
def test_store_migration_adds_conversion_time_only_to_the_target(local) -> None:
    estimates = {CELL: {"pages": 300, "millisecondsPerPage": 40}}
    cluster = dataclasses.replace(_cluster_config(), store_migration_estimates=estimates)
    observation = (local_hold if local else restic_hold)(
        statefulset_image=IMAGE_B, statefulset_replicas=1, statefulset_pre_upgrade_snapshot=POINT,
        statefulset_store_restore_point=POINT, statefulset_target_applied_at=NOW - CONFIG.upgrade_ready_deadline,
        statefulset_store_migration="migrate:" + POINT, pod_ready=False)
    config = cluster.migration_timing(CONFIG, CELL, observation)
    assert config.upgrade_ready_deadline == CONFIG.upgrade_ready_deadline + timedelta(seconds=12)
    assert cluster.migration_timing(CONFIG, OTHER, observation) == CONFIG
    for changes in (dict(statefulset_store_migration="rollback"), dict(statefulset_store_restore_point=None),
                    dict(statefulset_hold_kind=None)):
        assert cluster.migration_timing(CONFIG, CELL, dataclasses.replace(observation, **changes)) == CONFIG
    shortened = dataclasses.replace(CONFIG, upgrade_rebuild_deadline=CONFIG.upgrade_ready_deadline + timedelta(seconds=1))
    assert cluster.migration_timing(shortened, CELL, observation).upgrade_ready_deadline == shortened.upgrade_rebuild_deadline
    for elapsed, expected in ((12, "upgrade"), (13, "restore")):
        decision = decide(_row(hold_kind="upgrade", hold_started_at=STARTED), RolloutRow(), observation,
                          now=NOW + timedelta(seconds=elapsed), cell_image=IMAGE_B, start_upgrade=False, config=config,
                          **({"storage": MIGRATING} if local else {}))
        assert decision.hold_kind == expected


class DurableRow:
    """One cell's row and the objects applied to the fake cluster, with no database: all that outlives a process."""

    def __init__(self, monkeypatch, row: CellRow, config, cluster: FakeClusterGateway | None = None):
        self.row, self.config, self.cluster = row, config, cluster or FakeClusterGateway()
        monkeypatch.setattr(reconcile.db, "write_observed", self.persist)
        material = {"bearer_current": "sample", "backup_password": "sample", "volume_passphrase": "sample"}
        for owner, name, answer in ((reconcile.db, "read_import", None), (reconcile.db, "read_exports", []),
                                    (reconcile.db, "write_rollout", None),
                                    (reconcile, "_resolve_secret_material", (material, 1))):
            monkeypatch.setattr(owner, name, AsyncMock(return_value=answer))

    async def persist(self, connection, cell, updates):
        assert cell == self.row.cell_id
        self.row = dataclasses.replace(self.row, **updates)

    @property
    def custody(self) -> dict:
        return json.loads(self.row.custody_observation or "{}")

    async def advance(self, observation, memory=None):
        # A fresh loop on each pass has only the durable row and the objects applied to the fake cluster.
        await reconcile._reconcile_row(
            None, self.cluster, FakeHetznerVolumeProvider(), _secrets_config(), self.config, CONFIG, NOW,
            self.row, observation, RolloutRow(), IMAGE_B, observation.statefulset_render_digest or "",
            start_upgrade=False, start_backup=False, is_render_digest_candidate=False, refusal_parked=False,
            memory=memory or reconcile.LoopMemory(), fleet_observations={CELL: observation}, managed_work=set(),
            default_backup_retention=reconcile.DefaultBackupRetention(self.cluster, qualified=False))
        manifests = list(self.cluster.applied.values())
        return statefulset(manifests)["spec"]["replicas"], secret_data(manifests).get("store-create")


async def test_the_row_holds_an_attempt_before_its_pod_starts(monkeypatch) -> None:
    """Defect: only the volume remembers a failed conversion, so a cell on a new volume converts again by itself."""
    durable = DurableRow(monkeypatch, _row(hold_kind="upgrade", hold_started_at=STARTED), _cluster_config())
    order = []
    persist, apply = durable.persist, durable.cluster.apply_all

    async def persisted(*arguments):
        await persist(*arguments)
        order.append("row" if "store_attempt" in durable.custody else "other")

    def applied(manifests):
        order.extend(manifest["kind"] for manifest in manifests)
        return apply(manifests)

    monkeypatch.setattr(reconcile.db, "write_observed", persisted)
    monkeypatch.setattr(durable.cluster, "apply_all", applied)
    ready = restic_hold(statefulset_pre_upgrade_snapshot=POINT, statefulset_store_restore_point=POINT)
    await durable.advance(ready)
    assert durable.custody["store_attempt"] == open_attempt()
    assert order.index("row") < order.index("Secret")
    running = dataclasses.replace(ready, statefulset_replicas=1, statefulset_target_applied_at=NOW)
    await durable.advance(running)
    assert durable.custody["store_attempt"] == open_attempt()


async def test_store_creation_reconciles_the_durable_row_before_starting_a_pod(monkeypatch) -> None:
    config = store_config(store_creation_images=(IMAGE_B,))
    durable = DurableRow(monkeypatch, fresh(), config)
    cluster, advance = durable.cluster, durable.advance

    assert await advance(ClusterObservation()) == (0, None)
    assert durable.custody["store_creation"] == {"pending": True}
    claim = _observed_from_applied(cluster, CELL, pvc_exists=True, pod_ready=False, pod_exists=False)
    assert await advance(claim) == (1, "1")
    assert durable.custody["store_creation"]["claim"] == claim.pvc_uid
    running = _observed_from_applied(cluster, CELL, pvc_exists=True, pod_init_completed=True,
                                     ready_pod_ip="10.42.0.9")
    cluster.readiness = {CELL: readiness("store")}
    assert await advance(running) == (1, None)
    assert durable.row.ready and durable.row.observed_image == IMAGE_B
    assert durable.custody["store_creation"] == {"pending": False}


@pytest.mark.parametrize(("wrong", "claimed"), [((IMAGE_A,), False), ((IMAGE_A,), True), ((), True)])
async def test_a_waiting_new_cell_starts_once_the_image_list_is_right_again(monkeypatch, wrong, claimed) -> None:
    right = store_config(store_creation_images=(IMAGE_B,))
    durable = DurableRow(monkeypatch, fresh(), right)
    cluster, advance = durable.cluster, durable.advance
    await advance(ClusterObservation())
    seen = _observed_from_applied(cluster, CELL, pvc_exists=True, pod_ready=False, pod_exists=False)
    if claimed:
        assert await advance(seen) == (1, "1")
        seen = _observed_from_applied(cluster, CELL, pvc_exists=True, pod_ready=False, pod_init_completed=False)
    durable.config = store_config(store_creation_images=wrong)
    for _ in range(2):
        await advance(seen)
        assert durable.row.last_error_code == "STORE_CREATION_IMAGE_REQUIRED"
    durable.config = right
    assert await advance(seen) == (1, "1")
    cluster.readiness = {CELL: readiness("store")}
    await advance(_observed_from_applied(cluster, CELL, pvc_exists=True, pod_init_completed=True,
                                         ready_pod_ip="10.42.0.9"))
    assert durable.row.ready and durable.row.last_error_code is None


@pytest.mark.parametrize("claimed", [False, True])
async def test_an_emptied_image_list_starts_a_waiting_new_cell_on_files(monkeypatch, claimed) -> None:
    """Defect: with creation turned off, a new cell that had reserved it waited for an image for ever."""
    creating = store_config(store_creation_images=(IMAGE_B,))
    durable = DurableRow(monkeypatch, fresh(), creating)
    cluster, advance = durable.cluster, durable.advance
    await advance(ClusterObservation())
    seen = _observed_from_applied(cluster, CELL, pvc_exists=True, pod_ready=False, pod_exists=False)
    if claimed:  # the claim is recorded, and the apply that starts the pod never lands
        await advance(seen)
        assert "claim" in durable.custody["store_creation"]
    durable.config = _cluster_config()
    assert await advance(seen) == (1, None)
    assert durable.custody["store_creation"] == {"pending": False}
    durable.config = creating  # a later image grants this cell nothing
    cluster.readiness = {CELL: readiness("file")}
    running = _observed_from_applied(cluster, CELL, pvc_exists=True, pod_init_completed=True, ready_pod_ip="10.42.0.9")
    assert await advance(running) == (1, None)
    assert durable.row.ready and durable.row.last_error_code is None


@pytest.mark.parametrize("held", [
    3, "migrate", ["migrate"], {}, {"action": "migrate"}, {"action": "other", "retry_after": "a" * 64},
    {"action": ["migrate"], "retry_after": "a" * 64}, {"action": "migrate", "retry_after": 3},
])
async def test_a_malformed_store_attempt_stops_only_its_own_cell(monkeypatch, held) -> None:
    """Defect: one hand-edited or newer record raised before the rows' own error boundaries, and no cell reconciled."""
    malformed = _row(custody_observation=json.dumps({"store_attempt": held}))
    good = dataclasses.replace(malformed, cell_id="b" * 16,
                               custody_observation=json.dumps({"store_attempt": open_attempt()}))
    assert reconcile._store_attempts([malformed, good]) == {good.cell_id: open_attempt()}
    durable = DurableRow(monkeypatch, malformed, _cluster_config())
    with pytest.raises((AttributeError, KeyError, TypeError, ValueError)):
        await durable.advance(ClusterObservation())
    assert not durable.cluster.applied


async def test_a_new_cell_that_came_up_on_files_is_an_error_and_not_ready(monkeypatch, caplog) -> None:
    """Defect: the API server refuses the creation key, the cell starts on files and nobody ever hears of it."""
    config = store_config(store_creation_images=(IMAGE_B,))
    durable = DurableRow(monkeypatch, fresh(), config)
    cluster, advance = durable.cluster, durable.advance
    await advance(ClusterObservation())
    await advance(_observed_from_applied(cluster, CELL, pvc_exists=True, pod_ready=False, pod_exists=False))
    running = _observed_from_applied(cluster, CELL, pvc_exists=True, pod_init_completed=True,
                                     ready_pod_ip="10.42.0.9")
    # No answer yet: unknown stays unknown, and the pod keeps running.
    assert await advance(running) == (1, None)
    assert (durable.row.ready, durable.row.last_error_code) == (False, "STORE_CREATION_UNCONFIRMED")
    cluster.readiness = {CELL: readiness("file")}
    for _ in range(2):
        assert await advance(running) == (1, None)
        assert (durable.row.ready, durable.row.last_error_code) == (False, "STORE_CREATION_WRONG_MODE")
    assert caplog.text.count("STORE_CREATION_WRONG_MODE") == 1
    # The operator can accept the cell on files, and a later pass clears the code.
    durable.config = _cluster_config()
    await advance(running)
    assert durable.row.ready and durable.row.last_error_code is None
    assert durable.custody["store_creation"] == {"pending": False}


async def test_an_import_ends_the_check_of_a_new_cells_mode() -> None:
    claim = {"store_creation": {"pending": True, "claim": "first"}}
    done = ClusterObservation(pod_init_completed=True)
    unconfirmed = reconcile._creation_record(fresh(), done, claim, (IMAGE_B,))
    assert unconfirmed == {"pending": False, "confirmed": False}
    importing = dataclasses.replace(fresh(), hold_kind="import")
    assert reconcile._creation_record(importing, done, {"store_creation": unconfirmed}, (IMAGE_B,)) == {
        "pending": False}
