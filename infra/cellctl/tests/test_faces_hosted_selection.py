"""add-face-search D9a: the operator's face search enablement reaches the named cell and no other."""

from __future__ import annotations

import dataclasses
import json

import pytest

from cellctl import main, reconcile
from cellctl.manifests import check_model_env, render_statefulset
from cellctl.state import CellRow

from .test_manifests import _spec
from .test_reconcile import _secrets_config, tenant_uuid

ENABLED = "aaaaaaaaaaaaaaaa"
OTHER = "bbbbbbbbbbbbbbbb"


def _digest(cell_id: str, config: reconcile.ClusterConfig) -> str:
    row = CellRow(cell_id=cell_id, tenant_id=tenant_uuid(cell_id), storage_gib=10,
                  rollout_priority=1, desired_state="running", desired_image=None, generation=1)
    return reconcile._compute_render_digest(row, config, _secrets_config())


def _media_env(cell_id: str, config: reconcile.ClusterConfig) -> dict[str, str | None]:
    spec = _spec(cell_id=cell_id, faces_hosted=config.faces_hosted_for_cell(cell_id), model_env=config.model_env)
    env = render_statefulset(spec)["spec"]["template"]["spec"]["containers"][0]["env"]
    return {entry["name"]: entry.get("value") for entry in env}


def test_only_the_cell_the_operator_names_runs_faces(monkeypatch) -> None:
    monkeypatch.setenv("CELLCTL_B2_BUCKET_NAME", "bucket")
    monkeypatch.setenv("CELLCTL_B2_ENDPOINT", "https://s3.example")
    monkeypatch.setenv("CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME", "backup-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_STAGING_BUCKET_NAME", "staging-bucket")
    monkeypatch.setenv("CELLCTL_CELL_DATA_ENDPOINT", "https://s3.cell-data.example")
    monkeypatch.setenv("CELLCTL_FACES_HOSTED_CELL_IDS", json.dumps([ENABLED]))
    selected = main.build_cluster_config()
    unselected = dataclasses.replace(selected, faces_hosted_cell_ids=())

    # The runtime's face_store.deployment_refusal reads exactly "1"; every other cell refuses faces.
    enabled_env = _media_env(ENABLED, selected)
    other_env = _media_env(OTHER, selected)
    assert enabled_env["EXOMEM_FACES_HOSTED"] == "1"
    assert enabled_env["EVERMATTER_DISABLE_CLIP"] == ""
    assert "EXOMEM_FACES_HOSTED" not in other_env
    assert "EVERMATTER_DISABLE_CLIP" not in other_env
    assert _digest(ENABLED, selected) != _digest(ENABLED, unselected)
    assert _digest(OTHER, selected) == _digest(OTHER, unselected)

    cluster_clip_off = dataclasses.replace(selected, model_env={"EXOMEM_DISABLE_CLIP": "1"})
    assert _media_env(ENABLED, cluster_clip_off)["EVERMATTER_DISABLE_CLIP"] == ""
    assert "EXOMEM_DISABLE_CLIP" not in _media_env(ENABLED, cluster_clip_off)
    assert _media_env(OTHER, cluster_clip_off)["EXOMEM_DISABLE_CLIP"] == "1"


def test_a_cluster_wide_model_env_cannot_enable_faces_in_every_cell() -> None:
    with pytest.raises(ValueError, match="EXOMEM_FACES_HOSTED"):
        check_model_env({"EXOMEM_FACES_HOSTED": "1"})
