"""name-the-serving-vault D4: a cell's label, primary vault and read-only switch render for that cell only."""

from __future__ import annotations

import dataclasses
import json

import pytest

from cellctl import main, manifests, reconcile
from cellctl.state import CellRow

from .test_reconcile import _cluster_config, _secrets_config, tenant_uuid

CANARY = "aaaaaaaaaaaaaaaa"
OTHER = "bbbbbbbbbbbbbbbb"
PRIMARY = {"primaryLabel": "Home", "primaryAddress": "https://memory.example/mcp", "primaryVaultId": "cccccccccccccccc"}


def _env(config: reconcile.ClusterConfig, cell_id: str, *, read_only: bool = False) -> dict[str, str]:
    """The serving container's environment, as `_reconcile_cell` builds the cell's spec."""
    spec = manifests.CellManifestSpec(
        cell_id=cell_id, image="registry.example/exomem-cell@sha256:" + "0" * 64, replicas=1, read_only=read_only,
        bearer_current="bearer-current-value", backup_password="backup-password-value",
        b2_key_id="b2-key-id-value", b2_key_secret="b2-key-secret-value",
        serving_vault=config.serving_vault_for_cell(cell_id),
        operator_read_only=config.operator_read_only_for_cell(cell_id))
    pod = manifests.render_statefulset(spec)["spec"]["template"]["spec"]
    return {entry["name"]: entry.get("value") for entry in pod["containers"][0]["env"]}


def _digest(cell_id: str, config: reconcile.ClusterConfig) -> str:
    row = CellRow(cell_id=cell_id, tenant_id=tenant_uuid(cell_id), storage_gib=10,
                  rollout_priority=1, desired_state="running", desired_image=None, generation=1)
    return reconcile._compute_render_digest(row, config, _secrets_config())


def test_an_entry_renders_its_settings_for_its_cell_only() -> None:
    config = dataclasses.replace(
        _cluster_config(), serving_vault_cell_settings={CANARY: {"label": "Old memory", **PRIMARY}})

    canary, other = _env(config, CANARY), _env(config, OTHER)

    assert {name: canary.get(name) for name in (
        "EXOMEM_VAULT_LABEL", "EXOMEM_PRIMARY_VAULT_LABEL", "EXOMEM_PRIMARY_VAULT_ADDRESS", "EXOMEM_PRIMARY_VAULT_ID",
    )} == {
        "EXOMEM_VAULT_LABEL": "Old memory", "EXOMEM_PRIMARY_VAULT_LABEL": "Home",
        "EXOMEM_PRIMARY_VAULT_ADDRESS": "https://memory.example/mcp", "EXOMEM_PRIMARY_VAULT_ID": "cccccccccccccccc",
    }
    assert not any("VAULT_LABEL" in name or "PRIMARY_VAULT" in name for name in other)


def test_read_only_renders_the_switch_every_cell_image_reads() -> None:
    config = dataclasses.replace(_cluster_config(), serving_vault_cell_settings={CANARY: {"readOnly": True}})

    assert _env(config, CANARY)["EXOMEM_CLOUD_READ_ONLY"] == "1"
    assert "EXOMEM_CLOUD_READ_ONLY" not in _env(config, OTHER)


def test_a_read_only_cell_stays_read_only_after_its_desired_state_leaves_read_only() -> None:
    """A finished import moves desired_state back to running; the operator's switch must still hold the move."""
    config = dataclasses.replace(_cluster_config(), serving_vault_cell_settings={CANARY: {"readOnly": True}})

    assert _env(config, CANARY, read_only=False)["EXOMEM_CLOUD_READ_ONLY"] == "1"


def test_a_change_re_renders_only_its_cell() -> None:
    base = _cluster_config()
    labelled = dataclasses.replace(base, serving_vault_cell_settings={CANARY: {"label": "Old memory"}})
    frozen = dataclasses.replace(base, serving_vault_cell_settings={CANARY: {"label": "Old memory", "readOnly": True}})

    assert _digest(OTHER, labelled) == _digest(OTHER, base)
    assert _digest(CANARY, labelled) != _digest(CANARY, base)
    assert _digest(CANARY, frozen) != _digest(CANARY, labelled)


def test_the_settings_load_from_the_chart_environment(monkeypatch) -> None:
    for name, value in {
        "CELLCTL_B2_BUCKET_NAME": "bucket", "CELLCTL_B2_ENDPOINT": "https://s3.example",
        "CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME": "backup-bucket", "CELLCTL_CELL_DATA_STAGING_BUCKET_NAME": "staging-bucket",
        "CELLCTL_CELL_DATA_ENDPOINT": "https://s3.cell-data.example",
        "CELLCTL_SERVING_VAULT_CELL_SETTINGS": json.dumps({CANARY: {"label": "Old memory", "readOnly": True}}),
    }.items():
        monkeypatch.setenv(name, value)

    config = main.build_cluster_config()

    assert config.serving_vault_for_cell(CANARY) == (("EXOMEM_VAULT_LABEL", "Old memory"),)
    assert config.operator_read_only_for_cell(CANARY)


@pytest.mark.parametrize("settings", [
    {"not-a-cell-id": {"label": "Old memory"}},
    {CANARY: {"colour": "blue"}},
    {CANARY: {"readOnly": "yes"}},
    {CANARY: {"label": "two\nlines"}},
    {CANARY: {"label": "x" * 41}},
    {CANARY: {"primaryLabel": "Home"}},
    {CANARY: {**PRIMARY, "primaryAddress": "ftp://memory.example"}},
    {CANARY: {**PRIMARY, "primaryAddress": "https://memory.example/a b"}},
    {CANARY: {**PRIMARY, "primaryVaultId": "not-an-id"}},
    {CANARY: {**PRIMARY, "primaryVaultId": CANARY}},
])
def test_an_invalid_entry_is_refused_at_load(settings) -> None:
    with pytest.raises(ValueError, match="serving vault"):
        dataclasses.replace(_cluster_config(), serving_vault_cell_settings=settings)
