"""Named store moves through whole reconcile passes: what starts, what waits, and how a move runs to its end."""

from __future__ import annotations

import json
from datetime import timedelta

import asyncpg
import pytest
import urllib3

from cellctl import reconcile
from cellctl.catalogue_build import BuildJob
from cellctl.decide import ReconcileConfig
from cellctl.manifests import (
    HOLD_ANNOTATION,
    STORE_MIGRATION_ANNOTATION,
    STORE_MOVE_ANNOTATION,
    STORE_SERVED_ANNOTATION,
    UPGRADE_TARGET_ANNOTATION,
    namespace_name,
)
from cellctl.state import MOVE

from .test_local_storage import LOCAL, MIGRATING
from .test_store_migration import (
    CANARY,
    CELL,
    IMAGE_B,
    NOW,
    OTHER,
    POINT,
    FakeClusterGateway,
    FakeHetznerVolumeProvider,
    WindowConfig,
    _observed_from_applied,
    _secrets_config,
    _seed_cell,
    store_config,
)

WINDOW = WindowConfig(enabled=True, lookback_days=7, min_coverage=0.5, default_hour_start=2, default_hour_end=5,
                      idle_minutes=15, force_minutes=15)
NIGHT = NOW.replace(hour=3, minute=46) + timedelta(days=1)
IDLE = {"inflight": 0, "last_request_age_seconds": 3600}
FILES = {"mode": "file", "last_outcome": None}
FAILED = {"mode": "file", "last_outcome": "CELL_STORE_SPACE_SHORT", "retry_after": POINT}


class Fleet:
    """Three serving cells on three nodes in their quiet hour. The first is the owner's, which no test names."""

    def __init__(self, database, connection, named, traffic=None, **states):
        self.database, self.connection, self.traffic = database, connection, traffic
        self.config = store_config(store_migration_cell_ids=named)
        self.cluster, self.memory = FakeClusterGateway(), reconcile.LoopMemory()
        self.secrets, self.provider = _secrets_config(), FakeHetznerVolumeProvider()
        self.seen: dict[str, dict] = {cell: {"statefulset_upgrade_window": "3 default"} for cell in (CANARY, CELL, OTHER)}
        self.states = {cell: states.get(name, FILES) for name, cell in (("canary", CANARY), ("cell", CELL), ("other", OTHER))}

    async def settle(self):
        for number, cell in enumerate(self.seen):
            await _seed_cell(self.database, cell, f"tenant-{number}")
        await self.sql("UPDATE exomem_cloud_cells SET last_backup_at = $1", NOW)
        for minute in (0, 1, 15):
            await self.run(NOW + timedelta(minutes=minute))
        await self.sql("UPDATE exomem_cloud_cells SET last_backup_at = $1", NIGHT - timedelta(hours=1))
        return self

    async def sql(self, statement, *arguments):
        owner = await asyncpg.connect(self.database.dsn(role="substrate_owner"))
        try:
            await owner.execute(statement, *arguments)
        finally:
            await owner.close()

    async def update(self, cell):
        await self.sql("UPDATE exomem_cloud_cells SET desired_image = $1 WHERE cell_id = $2", IMAGE_B, cell)

    def look(self):
        for number, (cell, seen) in enumerate(self.seen.items()):
            self.cluster.observations[cell] = _observed_from_applied(
                self.cluster, cell, ready_pod_ip=f"10.42.0.{number + 1}", pv_node=f"node-{number}", **seen)
            self.cluster.readiness[cell] = json.dumps(
                {"vault_store": self.states[cell], "traffic": self.traffic}).encode()

    async def run(self, now):
        if self.cluster.applied:
            self.look()
        await reconcile.reconcile_once(self.connection, self.cluster, self.provider, self.secrets, self.config, now=now,
                                       memory=self.memory, config=ReconcileConfig(upgrade_window=WINDOW))

    def statefulset(self, cell):
        return self.cluster.applied[(namespace_name(cell), "StatefulSet", "cell")]

    def notes(self, cell):
        return self.statefulset(cell)["metadata"]["annotations"]

    def moving(self):
        return [cell for cell in self.seen if STORE_MIGRATION_ANNOTATION in self.notes(cell)]

    async def record(self, cell):
        value = await self.connection.fetchval(
            "SELECT custody_observation::text FROM exomem_cloud_cells WHERE cell_id = $1", cell)
        return json.loads(value)["store_move"]


@pytest.fixture
async def connection(cell_db):
    opened = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    try:
        yield opened
    finally:
        await opened.close()


async def test_a_move_that_starts_by_patch_runs_to_its_end_while_another_cells_update_waits(cell_db, connection):
    """Defects: the mark is lost at the patch or at the apply, so the cell stays stopped without a restore point; or
    an image update of another cell starts beside the move."""
    fleet = await Fleet(cell_db, connection, (CELL,)).settle()
    await fleet.update(OTHER)
    fleet.seen[CELL]["catalogue_builds"] = (BuildJob("build", IMAGE_B, "node-1", NIGHT, succeeded=True),)
    await fleet.run(NIGHT)
    assert fleet.notes(CELL)[STORE_MOVE_ANNOTATION] == "true" and fleet.statefulset(CELL)["spec"]["replicas"] == 1

    del fleet.seen[CELL]["catalogue_builds"]
    states, marks = [], []
    for number in range(1, 12):
        notes = fleet.notes(CELL)
        if HOLD_ANNOTATION not in notes:
            break
        assert HOLD_ANNOTATION not in fleet.notes(OTHER), "another cell's update started beside the move"
        fleet.seen[CELL].pop("backup_job_succeeded", None)
        if number >= 3 and "exomem.io/pre-upgrade-snapshot" not in notes:
            fleet.seen[CELL].update(backup_job_succeeded=True, backup_job_snapshot_id=POINT,
                                    backup_job_retention="restore-point")
        if "exomem.io/target-applied-at" in notes:
            fleet.states[CELL] = {"mode": "store", "last_outcome": "CELL_STORE_MIGRATED"}
        await fleet.run(NIGHT + timedelta(seconds=30 * number))
        states.append((fleet.notes(CELL).get(HOLD_ANNOTATION), fleet.statefulset(CELL)["spec"]["replicas"]))
        marks.append(STORE_MOVE_ANNOTATION in fleet.notes(CELL))
    assert states[0] == ("upgrade", 0) and states[-1] == (None, 1)
    assert {kind for kind, _replicas in states} == {"upgrade", None}, "a restore hold means that the mark was lost"
    assert marks == [kind == "upgrade" for kind, _replicas in states]

    for minute in (8, 21, 22):
        await fleet.run(NIGHT + timedelta(minutes=minute))
    assert (await fleet.record(CELL))["state"] == "moved"
    assert fleet.notes(OTHER)[UPGRADE_TARGET_ANNOTATION] == IMAGE_B, "the waiting update never started"


@pytest.mark.parametrize("beside", ["an upgrade", "a volume move"])
async def test_an_update_beside_another_cells_hold_goes_on_without_the_action(cell_db, connection, beside):
    """Defect: the store action of an update starts while another cell is down."""
    fleet = await Fleet(cell_db, connection, (CELL,), other=FILES).settle()
    if beside == "an upgrade":
        fleet.config = store_config()
        await fleet.update(OTHER)
        await fleet.run(NIGHT)
        assert fleet.notes(OTHER)[HOLD_ANNOTATION] == "upgrade"
        fleet.config = store_config(store_migration_cell_ids=(CELL,))
    else:
        fleet.seen[OTHER].update(statefulset_hold_kind=MOVE, statefulset_hold_started_at=NIGHT)
    await fleet.update(CELL)
    await fleet.run(NIGHT + timedelta(minutes=1))
    assert fleet.notes(CELL)[UPGRADE_TARGET_ANNOTATION] == IMAGE_B
    assert fleet.moving() == []


async def test_a_move_waits_beside_another_cells_hold(cell_db, connection):
    fleet = await Fleet(cell_db, connection, (CELL,)).settle()
    fleet.seen[OTHER].update(statefulset_hold_kind=MOVE, statefulset_hold_started_at=NIGHT)
    await fleet.run(NIGHT)
    assert fleet.moving() == []


@pytest.mark.parametrize(("named", "moving"), [((CELL, OTHER), []), ((OTHER,), [OTHER])])
async def test_the_next_cell_waits_until_the_operator_takes_a_failed_one_off_the_list(
    cell_db, connection, named, moving,
):
    """Defect: one fault takes every named cell away in turn; or a failed cell blocks the others for ever."""
    fleet = await Fleet(cell_db, connection, (CELL, OTHER), cell=FAILED).settle()
    assert (await fleet.record(CELL))["state"] == "failed"
    fleet.config = store_config(store_migration_cell_ids=named)
    await fleet.run(NIGHT)
    assert fleet.moving() == moving


async def test_a_cell_named_together_with_a_failed_one_waits_from_the_first_pass(cell_db, connection):
    """Defect: the first pass had no record of the failed cell yet, so the other named cell started."""
    fleet = await Fleet(cell_db, connection, (), cell=FAILED).settle()
    fleet.config = store_config(store_migration_cell_ids=(CELL, OTHER))
    for _ in range(3):
        await fleet.run(NIGHT)
        assert fleet.moving() == []
    assert (await fleet.record(CELL))["state"] == "failed"


@pytest.mark.parametrize("record", ['[]', '{"store_move": "moved"}', '{"store_move": {"action": "migrate"}}'])
@pytest.mark.parametrize(("named", "moving"), [((CELL, OTHER), []), ((OTHER,), [OTHER])])
async def test_a_malformed_record_holds_the_named_cells_and_not_the_pass(cell_db, connection, record, named, moving):
    """Defect: one malformed record stops the whole pass; or it reads as no attempt, and the next cell starts."""
    fleet = await Fleet(cell_db, connection, (CELL, OTHER)).settle()
    fleet.config = store_config(store_migration_cell_ids=named)
    await fleet.sql("UPDATE exomem_cloud_cells SET custody_observation = $1 WHERE cell_id = $2", record, CELL)
    await fleet.run(NIGHT)
    assert fleet.moving() == moving


async def test_a_move_that_admission_cannot_answer_for_stops_no_cell(cell_db, connection, monkeypatch):
    """Defect: a cell is stopped for its move while admission is away, and cannot start again."""
    fleet = await Fleet(cell_db, connection, (CELL,)).settle()

    def away(*_arguments):
        raise urllib3.exceptions.ProtocolError("admission is away")

    with monkeypatch.context() as outage:
        outage.setattr(fleet.cluster, "probe_image_admission", away)
        await fleet.run(NIGHT)
        assert fleet.moving() == []
    await fleet.run(NIGHT + timedelta(minutes=1))
    assert fleet.moving() == [CELL]


@pytest.mark.parametrize("failure", ["the job fails", "the job never ends"])
async def test_a_failed_restore_point_stops_one_cell_once(cell_db, connection, caplog, failure):
    """Defect: one shared backup fault stops the named cells again and again in one window, and nothing says why."""
    fleet = await Fleet(cell_db, connection, (CELL, OTHER), traffic=IDLE).settle()
    begin = NIGHT.replace(minute=0)  # an idle cell starts at once, so the window has room for a second stop
    stops = []
    for minute in range(0, 70):
        # One answer without a mode comes long after the failure.
        fleet.states[CELL] = {"mode": "unknown"} if minute == 40 else FILES
        if failure == "the job fails":
            for cell in (CELL, OTHER):
                holding = STORE_MIGRATION_ANNOTATION in fleet.notes(cell)  # the Job is gone once the action is
                fleet.seen[cell].update(backup_job_failed=holding, backup_job_retention="restore-point" if holding else None,
                                        backup_job_failure_code="BACKUP_REPOSITORY_LOCKED" if holding else None)
        before = {cell: fleet.statefulset(cell)["spec"]["replicas"] for cell in (CELL, OTHER)}
        await fleet.run(begin + timedelta(minutes=minute))
        stops += [cell for cell in before if before[cell] == 1 and fleet.statefulset(cell)["spec"]["replicas"] == 0]
    assert stops == [CELL]
    assert HOLD_ANNOTATION not in fleet.notes(CELL) and fleet.statefulset(CELL)["spec"]["replicas"] == 1
    record = await fleet.record(CELL)
    assert (record["state"], record["error"]) == ("failed", "BACKUP_FAILED")
    if failure == "the job fails":
        assert "BACKUP_REPOSITORY_LOCKED" in caplog.text

    for cell in (CELL, OTHER):
        fleet.seen[cell] = {"statefulset_upgrade_window": "3 default"}
    fleet.config = store_config(store_migration_cell_ids=(OTHER,))
    await fleet.run(begin + timedelta(minutes=71))
    value = await connection.fetchval("SELECT custody_observation::text FROM exomem_cloud_cells WHERE cell_id = $1", CELL)
    assert "store_move" not in json.loads(value), "a later entry in the list must start afresh"


@pytest.mark.parametrize("route", ["a move", "an update"])
async def test_a_cell_on_a_new_volume_starts_no_second_attempt_by_itself(cell_db, connection, route):
    """Defect: a relocated cell lost its own record of a failed attempt, and the pass ignores the one on the row."""
    fleet = await Fleet(cell_db, connection, (CELL,)).settle()
    await fleet.sql("""UPDATE exomem_cloud_cells SET custody_observation = jsonb_set(custody_observation,
        '{store_attempt}', $1::text::jsonb) WHERE cell_id = $2""",
                    json.dumps({"action": "migrate", "retry_after": POINT}), CELL)
    if route == "an update":
        await fleet.update(CELL)
    await fleet.run(NIGHT)
    await fleet.run(NIGHT + timedelta(minutes=1))
    assert fleet.moving() == []
    assert (await fleet.record(CELL))["state"] == "failed"
    assert (UPGRADE_TARGET_ANNOTATION in fleet.notes(CELL)) == (route == "an update")


async def test_a_cell_that_served_and_then_lost_its_pod_keeps_its_saves(cell_db, connection):
    """Defect: the mark that a moved cell served is lost between two passes, so a pod that dies while the snapshot is
    still being deleted brings back the restore point over the saves made since."""
    fleet = Fleet(cell_db, connection, (CELL,))
    fleet.config = store_config(store_migration_cell_ids=(CELL,), storage=MIGRATING)
    for seen in fleet.seen.values():
        seen["pv_storage_class"] = LOCAL.class_name
    await fleet.settle()
    await fleet.sql("UPDATE exomem_cloud_cells SET last_backup_at = $1", NIGHT)
    served = None
    for number in range(0, 160):
        notes = fleet.notes(CELL)
        seen = fleet.seen[CELL]
        seen.pop("backup_job_succeeded", None)
        if notes.get("exomem.io/pre-upgrade-volume-snapshot") and "exomem.io/pre-upgrade-snapshot" not in notes:
            seen.update(backup_job_succeeded=True, backup_job_snapshot_id=POINT, backup_job_retention="restore-point")
        if "exomem.io/target-applied-at" in notes:
            fleet.states[CELL] = {"mode": "store", "last_outcome": "CELL_STORE_MIGRATED"}
        if served is None and STORE_SERVED_ANNOTATION in notes:
            served = number
        if served is not None:
            seen["pod_ready"] = False
        await fleet.run(NIGHT + timedelta(seconds=30 * number))
    assert served is not None, "the cell never served after its move"
    assert (fleet.notes(CELL)[HOLD_ANNOTATION], fleet.statefulset(CELL)["spec"]["replicas"]) == ("upgrade", 1)
    assert await connection.fetchval("SELECT last_error_code FROM exomem_cloud_cells WHERE cell_id = $1",
                                     CELL) == "UPGRADE_READINESS_TIMEOUT"


async def test_an_update_after_a_failed_restore_point_does_not_try_the_move_again(cell_db, connection):
    """Defect: the operator has not repaired the backups, and the next image update carries the action again."""
    fleet = await Fleet(cell_db, connection, (CELL,), traffic=IDLE).settle()
    await fleet.sql("""UPDATE exomem_cloud_cells SET custody_observation = jsonb_set(custody_observation,
        '{store_move}', $1::text::jsonb) WHERE cell_id = $2""",
                    json.dumps({"action": "migrate", "state": "failed", "error": "BACKUP_FAILED",
                                "at": NIGHT.isoformat()}), CELL)
    await fleet.update(CELL)
    await fleet.run(NIGHT)
    assert UPGRADE_TARGET_ANNOTATION in fleet.notes(CELL), "the update itself goes on"
    assert fleet.moving() == []
