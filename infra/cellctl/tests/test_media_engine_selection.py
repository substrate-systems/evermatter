"""cloud-multimodal-processing D7: an engine's switch renders into the selected cells and the fleet default."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime

import asyncpg

from cellctl import main, reconcile
from cellctl.manifests import (
    IMAGE_VIEW_MEMORY_MIB,
    IMAGE_VIEW_RAISE_MIB,
    MEDIA_ADMISSION_FRACTION,
    ResourceSettings,
    raise_memory,
)
from cellctl.state import CellRow, ClusterObservation
from cellctl.storage.fake_hetzner import FakeHetznerVolumeProvider

from .test_reconcile import (
    FakeClusterGateway,
    _cluster_config,
    _secrets_config,
    _seed_cell,
    tenant_uuid,
)

CANARY = "aaaaaaaaaaaaaaaa"
OTHER = "bbbbbbbbbbbbbbbb"


def test_only_a_selected_cell_changes_its_render_digest(monkeypatch) -> None:
    monkeypatch.setenv("CELLCTL_B2_BUCKET_NAME", "bucket")
    monkeypatch.setenv("CELLCTL_B2_ENDPOINT", "https://s3.example")
    monkeypatch.setenv("CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME", "backup-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_STAGING_BUCKET_NAME", "staging-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_ENDPOINT", "https://s3.cell-data.example")
    monkeypatch.setenv("CELLCTL_MEDIA_ENGINE_CELL_IDS", json.dumps({"documents": [CANARY], "ocr": [CANARY]}))
    selected = main.build_cluster_config()
    unselected = dataclasses.replace(selected, media_engine_cell_ids={})

    # A canary restarts its own cell; every other cell keeps the pod it runs.
    assert _digest(OTHER, selected) == _digest(OTHER, unselected)
    assert _digest(CANARY, selected) != _digest(CANARY, unselected)


async def _reconcile(cell_db, config: reconcile.ClusterConfig, *cell_ids: str) -> FakeClusterGateway:
    for cell_id in cell_ids:
        await _seed_cell(cell_db, cell_id, cell_id)
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    try:
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=datetime(2026, 1, 1, tzinfo=UTC))
    finally:
        await connection.close()
    return cluster


def _engines(cluster: FakeClusterGateway, cell_id: str) -> str | None:
    pod = cluster.applied[("exo-cell-" + cell_id, "StatefulSet", "cell")]["spec"]["template"]["spec"]
    env = {entry["name"]: entry.get("value") for entry in pod["containers"][0]["env"]}
    return env.get("EXOMEM_MEDIA_ENGINES")


def _digest(cell_id: str, config: reconcile.ClusterConfig) -> str:
    row = CellRow(cell_id=cell_id, tenant_id=tenant_uuid(cell_id), storage_gib=10,
                  rollout_priority=1, desired_state="running", desired_image=None, generation=1)
    return reconcile._compute_render_digest(row, config, _secrets_config())


async def test_reconcile_renders_the_engine_switch_into_selected_cells_only(cell_db) -> None:
    config = dataclasses.replace(
        _cluster_config(), media_engine_cell_ids={"documents": (CANARY, OTHER), "ocr": (CANARY,)}
    )
    cluster = await _reconcile(cell_db, config, CANARY, OTHER)

    assert _engines(cluster, CANARY) == "documents,ocr"
    assert _engines(cluster, OTHER) == "documents"


async def test_a_cell_in_no_list_runs_the_fleet_default(cell_db) -> None:
    config = dataclasses.replace(_cluster_config(), media_engine_fleet_default=("ocr", "documents"))
    cluster = await _reconcile(cell_db, config, CANARY, OTHER)

    # Sorted, so the same set renders the same value whatever order the chart lists it in.
    assert _engines(cluster, CANARY) == "documents,ocr"
    assert _engines(cluster, OTHER) == "documents,ocr"


async def test_a_cells_own_entries_add_to_the_fleet_default(cell_db) -> None:
    config = dataclasses.replace(
        _cluster_config(),
        media_engine_fleet_default=("documents",),
        media_engine_cell_ids={"ocr": (CANARY,), "documents": (CANARY,)},
    )
    cluster = await _reconcile(cell_db, config, CANARY, OTHER)

    assert _engines(cluster, CANARY) == "documents,ocr"
    assert _engines(cluster, OTHER) == "documents"


async def test_an_empty_fleet_default_renders_no_switch_into_a_cell(cell_db, monkeypatch) -> None:
    monkeypatch.setenv("CELLCTL_B2_BUCKET_NAME", "bucket")
    monkeypatch.setenv("CELLCTL_B2_ENDPOINT", "https://s3.example")
    monkeypatch.setenv("CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME", "backup-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_STAGING_BUCKET_NAME", "staging-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_ENDPOINT", "https://s3.cell-data.example")
    monkeypatch.setenv("CELLCTL_MEDIA_ENGINE_FLEET_DEFAULT", "[]")
    config = dataclasses.replace(main.build_cluster_config(), media_engine_cell_ids={"ocr": (CANARY,)})
    assert config.media_engine_fleet_default == ()

    cluster = await _reconcile(cell_db, config, CANARY, OTHER)

    # No variable at all, as before the default existed, so no other cell's pod changes.
    assert _engines(cluster, OTHER) is None
    assert _engines(cluster, CANARY) == "ocr"


def test_a_default_that_names_what_a_cell_already_runs_restarts_no_cell(monkeypatch) -> None:
    monkeypatch.setenv("CELLCTL_B2_BUCKET_NAME", "bucket")
    monkeypatch.setenv("CELLCTL_B2_ENDPOINT", "https://s3.example")
    monkeypatch.setenv("CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME", "backup-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_STAGING_BUCKET_NAME", "staging-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_ENDPOINT", "https://s3.cell-data.example")
    per_cell = {"documents": (CANARY, OTHER), "ocr": (CANARY, OTHER)}
    rolled_out = dataclasses.replace(main.build_cluster_config(), media_engine_cell_ids=per_cell)
    with_default = dataclasses.replace(rolled_out, media_engine_fleet_default=("ocr", "documents"))

    assert _digest(CANARY, with_default) == _digest(CANARY, rolled_out)
    assert _digest(OTHER, with_default) == _digest(OTHER, rolled_out)

    # The precondition matters: a cell the per-cell list misses does change.
    partial = dataclasses.replace(rolled_out, media_engine_cell_ids={"documents": (CANARY,), "ocr": (CANARY,)})
    partial_with_default = dataclasses.replace(partial, media_engine_fleet_default=("ocr", "documents"))
    assert _digest(OTHER, partial_with_default) != _digest(OTHER, partial)


def test_frame_selection_changes_only_the_selected_cells_digest(monkeypatch) -> None:
    monkeypatch.setenv("CELLCTL_B2_BUCKET_NAME", "bucket")
    monkeypatch.setenv("CELLCTL_B2_ENDPOINT", "https://s3.example")
    monkeypatch.setenv("CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME", "backup-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_STAGING_BUCKET_NAME", "staging-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_ENDPOINT", "https://s3.cell-data.example")
    monkeypatch.setenv("CELLCTL_MEDIA_ENGINE_CELL_IDS", json.dumps({"frames": [CANARY]}))
    selected = main.build_cluster_config()
    unselected = dataclasses.replace(selected, media_engine_cell_ids={})

    assert selected.media_engines_for_cell(CANARY) == "frames"
    assert selected.media_engines_for_cell(OTHER) == ""
    assert _digest(CANARY, selected) != _digest(CANARY, unselected)
    assert _digest(OTHER, selected) == _digest(OTHER, unselected)


def test_images_raise_the_cell_pods_memory_to_cover_the_decode_budget() -> None:
    config = dataclasses.replace(_cluster_config(), media_engine_cell_ids={"images": (CANARY,)})

    raised, _ = config.workload_for_cell(CANARY)
    default, _ = config.workload_for_cell(OTHER)

    # The child's VmData limit is scheduler-visible: a node cannot overcommit it. The
    # raise is the budget divided by the admission fraction, so the admission ceiling
    # grows by the whole budget and ingestion keeps its headroom.
    assert raised.memory_request == raise_memory(default.memory_request, IMAGE_VIEW_RAISE_MIB)
    assert raised.memory_limit == raise_memory(default.memory_limit, IMAGE_VIEW_RAISE_MIB)
    assert raised == dataclasses.replace(
        ResourceSettings(),
        memory_request=raise_memory(ResourceSettings().memory_request, IMAGE_VIEW_RAISE_MIB),
        memory_limit=raise_memory(ResourceSettings().memory_limit, IMAGE_VIEW_RAISE_MIB),
    )
    assert IMAGE_VIEW_RAISE_MIB * MEDIA_ADMISSION_FRACTION >= IMAGE_VIEW_MEMORY_MIB


def test_the_image_budget_and_fraction_match_the_runtimes_constants() -> None:
    # cellctl's raise must match what the runtime enforces and reserves: the child's
    # VmData cap is the budget, and admission takes the same fraction of the limit.
    from evermatter import media_brakes

    assert IMAGE_VIEW_MEMORY_MIB == media_brakes.IMAGES_VMDATA_MIB
    assert MEDIA_ADMISSION_FRACTION == media_brakes._DEFAULT_ADMISSION_FRACTION


async def test_a_cell_refused_by_its_node_renders_no_engine_and_no_raise(cell_db) -> None:
    config = dataclasses.replace(
        _cluster_config(), media_engine_cell_ids={"images": (CANARY,), "frames": (CANARY,)}
    )
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    await _seed_cell(cell_db, CANARY, CANARY)
    cluster = FakeClusterGateway()
    # A cell pinned to a node whose free memory is under the decode budget.
    cluster.observations[CANARY] = ClusterObservation(pv_node="node-a", pod_node="node-a")
    cluster.node_memory_map = {"node-a": (4 * 1024**3, int(3.6 * 1024**3))}
    try:
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=datetime(2026, 1, 1, tzinfo=UTC))
    finally:
        await connection.close()

    pod = cluster.applied[("exo-cell-" + CANARY, "StatefulSet", "cell")]["spec"]["template"]["spec"]
    env = {entry["name"]: entry.get("value") for entry in pod["containers"][0]["env"]}
    # Only the refused engine drops; the cell keeps its pod and its other engines.
    assert env["EXOMEM_MEDIA_ENGINES"] == "frames"
    assert pod["containers"][0]["resources"]["requests"]["memory"] == ResourceSettings().memory_request


async def test_a_refusal_lifts_when_the_node_gains_room(cell_db) -> None:
    config = dataclasses.replace(_cluster_config(), media_engine_cell_ids={"images": (CANARY,)})
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    await _seed_cell(cell_db, CANARY, CANARY)
    cluster = FakeClusterGateway()
    cluster.observations[CANARY] = ClusterObservation(pv_node="node-a", pod_node="node-a")
    try:
        cluster.node_memory_map = {"node-a": (4 * 1024**3, int(3.6 * 1024**3))}
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=datetime(2026, 1, 1, tzinfo=UTC))
        assert _engines(cluster, CANARY) is None

        # Denials are recomputed each pass: more headroom renders the engine in.
        cluster.node_memory_map = {"node-a": (8 * 1024**3, 1 * 1024**3)}
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=datetime(2026, 1, 2, tzinfo=UTC))
        assert _engines(cluster, CANARY) == "images"
        pod = cluster.applied[("exo-cell-" + CANARY, "StatefulSet", "cell")]["spec"]["template"]["spec"]
        assert pod["containers"][0]["resources"]["requests"]["memory"] == raise_memory(
            ResourceSettings().memory_request, IMAGE_VIEW_RAISE_MIB)
    finally:
        await connection.close()


async def test_a_failed_node_read_keeps_rendering_cells_and_holds_new_selections(cell_db) -> None:
    config = dataclasses.replace(
        _cluster_config(), media_engine_cell_ids={"images": (CANARY, OTHER)}
    )
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    await _seed_cell(cell_db, CANARY, CANARY)
    await _seed_cell(cell_db, OTHER, OTHER)
    cluster = FakeClusterGateway()
    cluster.observations[CANARY] = ClusterObservation(pv_node="node-a", pod_node="node-a")
    cluster.observations[OTHER] = ClusterObservation(pv_node="node-a", pod_node="node-a")
    cluster.node_memory_map = {"node-a": (16 * 1024**3, 1 * 1024**3)}
    try:
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=datetime(2026, 1, 1, tzinfo=UTC))
        assert _engines(cluster, CANARY) == "images"

        # A failed read must not restart the rendering cell out of the engine; only a
        # selection that has not rendered yet waits for a successful read. OTHER rendered
        # in pass one too, so re-seed it out of the engine to pose as the new selection.
        cluster.applied[("exo-cell-" + OTHER, "StatefulSet", "cell")]["spec"]["template"]["spec"][
            "containers"][0]["env"] = [
            entry for entry in cluster.applied[("exo-cell-" + OTHER, "StatefulSet", "cell")]["spec"]["template"][
                "spec"]["containers"][0]["env"]
            if entry["name"] != "EXOMEM_MEDIA_ENGINES"
        ]
        cluster.node_memory_fails = True
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=datetime(2026, 1, 2, tzinfo=UTC))
    finally:
        await connection.close()

    assert _engines(cluster, CANARY) == "images"
    assert _engines(cluster, OTHER) is None


async def test_the_fit_check_does_not_flap_in_the_steady_state(cell_db) -> None:
    # The reproduction: a 4 GiB node, 2 GiB of other pods, the cell's base request
    # 512 MiB. Once the raise applies, the cell's own request already holds the budget,
    # so every later pass admits the engine again instead of alternating.
    config = dataclasses.replace(_cluster_config(), media_engine_cell_ids={"images": (CANARY,)})
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    await _seed_cell(cell_db, CANARY, CANARY)
    cluster = FakeClusterGateway()
    cluster.observations[CANARY] = ClusterObservation(pv_node="node-a", pod_node="node-a")
    cluster.node_memory_map = {"node-a": (4 * 1024**3, 2 * 1024**3)}
    try:
        for day in range(1, 5):
            await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                           _secrets_config(), config, now=datetime(2026, 1, day, tzinfo=UTC))
            assert _engines(cluster, CANARY) == "images", f"pass {day} dropped the engine"
    finally:
        await connection.close()


async def test_cells_sharing_a_node_are_checked_together_in_a_stable_order(cell_db) -> None:
    # Room for exactly one raised cell (3072 MiB free, 1792 each): the same cell wins
    # on every pass, and the other never renders the engine while the winner holds it.
    config = dataclasses.replace(
        _cluster_config(), media_engine_cell_ids={"images": (CANARY, OTHER)}
    )
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    await _seed_cell(cell_db, CANARY, CANARY)
    await _seed_cell(cell_db, OTHER, OTHER)
    cluster = FakeClusterGateway()
    cluster.observations[CANARY] = ClusterObservation(pv_node="node-a", pod_node="node-a")
    cluster.observations[OTHER] = ClusterObservation(pv_node="node-a", pod_node="node-a")
    cluster.node_memory_map = {"node-a": (4 * 1024**3, 1 * 1024**3)}
    try:
        for day in range(1, 4):
            await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                           _secrets_config(), config, now=datetime(2026, 1, day, tzinfo=UTC))
            # CANARY sorts before OTHER, so it is the deterministic winner.
            assert _engines(cluster, CANARY) == "images", f"pass {day} dropped the winner"
            assert _engines(cluster, OTHER) is None, f"pass {day} admitted the loser too"
    finally:
        await connection.close()


async def test_an_unpinned_cell_is_left_to_the_scheduler(cell_db) -> None:
    config = dataclasses.replace(_cluster_config(), media_engine_cell_ids={"images": (CANARY,)})
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    await _seed_cell(cell_db, CANARY, CANARY)
    cluster = FakeClusterGateway()
    # No PV or pod node observed yet: the raised request itself is the scheduler's check.
    cluster.node_memory_map = {"node-a": (4 * 1024**3, int(3.6 * 1024**3))}
    try:
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=datetime(2026, 1, 1, tzinfo=UTC))
    finally:
        await connection.close()

    assert _engines(cluster, CANARY) == "images"


async def test_a_job_pod_of_the_same_cell_is_not_the_request_a_rerender_frees(cell_db) -> None:
    # 1100 MiB free beside the serving pod's 512: the raise needs 1280 more and must be
    # refused. If the 256 MiB backup Job counted as the cell's own request, the check
    # would wrongly admit it — the Job does not stop when the cell pod restarts.
    config = dataclasses.replace(_cluster_config(), media_engine_cell_ids={"images": (CANARY,)})
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    await _seed_cell(cell_db, CANARY, CANARY)
    cluster = FakeClusterGateway()
    cluster.observations[CANARY] = ClusterObservation(pv_node="node-a", pod_node="node-a")
    try:
        # Pass one renders the cell at its base request: too little room, so the engine
        # is refused and the pod serves at 512 MiB without the raise.
        cluster.node_memory_map = {"node-a": (4 * 1024**3, int(3.6 * 1024**3))}
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=datetime(2026, 1, 1, tzinfo=UTC))
        # Now the node tightens: 1100 MiB free beside the cell, plus a 256 MiB Job of the same cell.
        other = 4 * 1024**3 - 1100 * 1024**2 - 512 * 1024**2 - 256 * 1024**2
        cluster.node_memory_map = {"node-a": (4 * 1024**3, other)}
        cluster.node_memory_job_pods = [(CANARY, "node-a", 256)]
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(),
                                       _secrets_config(), config, now=datetime(2026, 1, 2, tzinfo=UTC))
    finally:
        await connection.close()

    assert _engines(cluster, CANARY) is None
