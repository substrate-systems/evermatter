"""Per-cell native read engine configuration, rendering and digest tests."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from cellctl import main, reconcile
from cellctl.manifests import render_statefulset
from cellctl.state import CellRow

from .test_manifests import _spec
from .test_media_engine_selection import _reconcile
from .test_reconcile import _cluster_config, _secrets_config, tenant_uuid

CANARY = "aaaaaaaaaaaaaaaa"
OTHER = "bbbbbbbbbbbbbbbb"
ENGINE_ENV = "EVERMATTER_CLOUD_READ_ENGINE"
READ_ENV = "EVERMATTER_READ_DOOR_READ_MEMORY"
RECORD_ENV = "EVERMATTER_READ_DOOR_RECORD_MEMORY"


def _digest(cell_id: str, config: reconcile.ClusterConfig) -> str:
    row = CellRow(cell_id=cell_id, tenant_id=tenant_uuid(cell_id), storage_gib=10,
                  rollout_priority=1, desired_state="running", desired_image=None, generation=1)
    return reconcile._compute_render_digest(row, config, _secrets_config())


def _pod(cell_id: str, config: reconcile.ClusterConfig) -> dict:
    spec = _spec(cell_id=cell_id, read_engine_modes=config.read_engine_for_cell(cell_id))
    return render_statefulset(spec)["spec"]["template"]["spec"]


def _read_engine_env(container: dict) -> dict[str, str]:
    return {entry["name"]: entry["value"] for entry in container["env"]
            if entry["name"] in (ENGINE_ENV, READ_ENV, RECORD_ENV)}


async def test_only_the_named_cell_renders_read_engine_settings(monkeypatch, cell_db) -> None:
    monkeypatch.setenv("CELLCTL_B2_BUCKET_NAME", "bucket")
    monkeypatch.setenv("CELLCTL_B2_ENDPOINT", "https://s3.example")
    monkeypatch.setenv("CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME", "backup-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_STAGING_BUCKET_NAME", "staging-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_ENDPOINT", "https://s3.cell-data.example")
    monkeypatch.delenv("CELLCTL_READ_ENGINE_CELLS", raising=False)
    unselected = main.build_cluster_config()
    monkeypatch.setenv("CELLCTL_READ_ENGINE_CELLS", json.dumps({CANARY: {"read_memory": "shadow"}}))
    selected = main.build_cluster_config()
    # Use the reconcile fixture's image and storage settings for both cells.
    config = replace(_cluster_config(), read_engine_cells=selected.read_engine_cells)
    cluster = await _reconcile(cell_db, config, CANARY, OTHER)

    pod = cluster.applied[("exo-cell-" + CANARY, "StatefulSet", "cell")]["spec"]["template"]["spec"]
    assert _read_engine_env(pod["containers"][0]) == {ENGINE_ENV: "on", READ_ENV: "shadow", RECORD_ENV: "off"}
    assert all(not _read_engine_env(container) for container in pod["initContainers"])
    other_pod = cluster.applied[("exo-cell-" + OTHER, "StatefulSet", "cell")]["spec"]["template"]["spec"]
    assert not _read_engine_env(other_pod["containers"][0])
    assert not _read_engine_env(_pod(CANARY, unselected)["containers"][0])
    assert _pod(OTHER, selected) == _pod(OTHER, unselected)
    assert _digest(OTHER, selected) == _digest(OTHER, unselected)
    assert _digest(CANARY, selected) != _digest(CANARY, unselected)
    switched_on = replace(selected, read_engine_cells={CANARY: {"read_memory": "on"}})
    assert _digest(CANARY, switched_on) != _digest(CANARY, selected)


def test_omitted_modes_default_to_off_without_disabling_the_engine() -> None:
    unselected = _cluster_config()
    implicit = replace(unselected, read_engine_cells={CANARY: {}})
    explicit = replace(unselected, read_engine_cells={CANARY: {"read_memory": "off"}})
    assert _read_engine_env(_pod(CANARY, implicit)["containers"][0]) == {
        ENGINE_ENV: "on", READ_ENV: "off", RECORD_ENV: "off",
    }
    assert _digest(CANARY, implicit) == _digest(CANARY, explicit)
    assert _digest(CANARY, implicit) != _digest(CANARY, unselected)


@pytest.mark.parametrize(("selection", "message"), [
    ({"bad-id": {}}, "cell ID"),
    ({CANARY: {"another_command": "shadow"}}, "only read_memory and record_memory"),
    ({CANARY: {"read_memory": "sometimes"}}, "modes must be strings"),
    ({CANARY: {"record_memory": False}}, "modes must be strings"),
    ({CANARY: None}, "must be a mapping"),
    ([], "must map up to 1024"),
])
def test_invalid_read_engine_settings_are_refused(selection, message) -> None:
    with pytest.raises(ValueError, match=message):
        replace(_cluster_config(), read_engine_cells=selection)
