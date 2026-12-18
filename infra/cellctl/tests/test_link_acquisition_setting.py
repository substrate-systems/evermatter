"""acquire-sources-from-links: the link-acquisition setting renders per cell and fleet-wide, and restarts only the cells it changes."""

from __future__ import annotations

import dataclasses
import json

import pytest

from cellctl import main, manifests, reconcile
from cellctl.state import CellRow

from .test_reconcile import _cluster_config, _secrets_config, tenant_uuid

CANARY = "aaaaaaaaaaaaaaaa"
OTHER = "bbbbbbbbbbbbbbbb"


def _digest(cell_id: str, config: reconcile.ClusterConfig) -> str:
    row = CellRow(cell_id=cell_id, tenant_id=tenant_uuid(cell_id), storage_gib=10,
                  rollout_priority=1, desired_state="running", desired_image=None, generation=1)
    return reconcile._compute_render_digest(row, config, _secrets_config())


def _env(setting: str) -> dict[str, str]:
    spec = manifests.CellManifestSpec(
        cell_id=CANARY, image="registry.example/exomem-cell@sha256:" + "0" * 64, replicas=1, read_only=False,
        bearer_current="bearer-current-value", backup_password="backup-password-value",
        b2_key_id="b2-key-id-value", b2_key_secret="b2-key-secret-value", link_acquisition=setting)
    pod = manifests.render_statefulset(spec)["spec"]["template"]["spec"]
    return {entry["name"]: entry.get("value") for entry in pod["containers"][0]["env"]}


def test_a_cells_own_keys_win_over_the_fleet_default_one_by_one() -> None:
    config = dataclasses.replace(
        _cluster_config(),
        link_acquisition_fleet_default={"column": "hosted", "routes": {"feed-list": "off"}, "hosts": {"a.example": "link-only"}},
        link_acquisition_cell_settings={CANARY: {"routes": {"feed-list": "link-only", "page-capture": "off"}}},
    )

    assert json.loads(config.link_acquisition_for_cell(CANARY)) == {
        "column": "hosted", "routes": {"feed-list": "link-only", "page-capture": "off"}, "hosts": {"a.example": "link-only"}}
    assert json.loads(config.link_acquisition_for_cell(OTHER)) == {
        "column": "hosted", "routes": {"feed-list": "off"}, "hosts": {"a.example": "link-only"}}


def test_no_setting_renders_nothing_and_leaves_the_cells_own_column() -> None:
    config = _cluster_config()

    assert config.link_acquisition_for_cell(CANARY) == ""
    assert "EVERMATTER_LINK_ACQUISITION" not in _env(config.link_acquisition_for_cell(CANARY))


def test_the_setting_reaches_the_cells_runtime_as_one_json_value() -> None:
    value = _env('{"column":"business","routes":{"feed-list":"off"}}')["EVERMATTER_LINK_ACQUISITION"]

    assert json.loads(value) == {"column": "business", "routes": {"feed-list": "off"}}


def test_only_a_cell_whose_rendered_setting_changes_changes_its_render_digest() -> None:
    base = _cluster_config()
    canary = dataclasses.replace(base, link_acquisition_cell_settings={CANARY: {"routes": {"feed-list": "off"}}})

    assert _digest(OTHER, canary) == _digest(OTHER, base)
    assert _digest(CANARY, canary) != _digest(CANARY, base)


def test_a_fleet_default_that_a_cell_already_runs_restarts_no_cell() -> None:
    own = dataclasses.replace(_cluster_config(), link_acquisition_cell_settings={CANARY: {"column": "business"}})
    fleet = dataclasses.replace(own, link_acquisition_fleet_default={"column": "business"})

    assert _digest(CANARY, fleet) == _digest(CANARY, own)


def test_the_settings_load_from_the_chart_environment(monkeypatch) -> None:
    for name, value in {
        "CELLCTL_B2_BUCKET_NAME": "bucket", "CELLCTL_B2_ENDPOINT": "https://s3.example",
        "CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME": "backup-bucket", "CELLCTL_CELL_DATA_STAGING_BUCKET_NAME": "staging-bucket",
        "CELLCTL_CELL_DATA_ENDPOINT": "https://s3.cell-data.example",
        "CELLCTL_LINK_ACQUISITION_FLEET_DEFAULT": json.dumps({"column": "hosted"}),
        "CELLCTL_LINK_ACQUISITION_CELL_SETTINGS": json.dumps({CANARY: {"hosts": {"a.example": "off"}}}),
    }.items():
        monkeypatch.setenv(name, value)

    config = main.build_cluster_config()

    assert json.loads(config.link_acquisition_for_cell(CANARY)) == {"column": "hosted", "hosts": {"a.example": "off"}}


@pytest.mark.parametrize("setting", [
    {"unknown": 1},
    {"column": 3},
    {"routes": ["feed-list"]},
    {"hosts": {"a.example": 1}},
])
def test_a_malformed_setting_fails_when_the_settings_load(setting) -> None:
    with pytest.raises(ValueError, match="link acquisition setting"):
        dataclasses.replace(_cluster_config(), link_acquisition_fleet_default=setting)


def test_a_cloud_cell_cannot_take_the_personal_column() -> None:
    """Keeping a reserved page is a personal install's choice; the hosted service never stores one."""
    with pytest.raises(ValueError, match="cannot take the personal column"):
        dataclasses.replace(_cluster_config(), link_acquisition_fleet_default={"column": "personal"})


def test_a_cloud_cell_refuses_every_column_whose_pack_reservation_is_record(monkeypatch) -> None:
    """The refusal keys on the declared reservation action, so a new personal column needs no cellctl change."""
    reservations = {**reconcile._LINK_ACQUISITION_COLUMN_RESERVATIONS, "owner-device": "record"}
    monkeypatch.setattr(reconcile, "_LINK_ACQUISITION_COLUMN_RESERVATIONS", reservations)
    monkeypatch.setattr(reconcile, "LINK_ACQUISITION_COLUMNS", frozenset(reservations))

    with pytest.raises(ValueError, match="cannot take the owner-device column"):
        dataclasses.replace(_cluster_config(), link_acquisition_fleet_default={"column": "owner-device"})


def test_a_pack_reservation_outside_the_declared_ones_is_refused(monkeypatch, tmp_path) -> None:
    """A typo in the pack must stop cellctl, as it stops the runtime, not let a column through."""
    pack = tmp_path / "link-providers.yaml"
    pack.write_text(
        "reservations: [record, link-only]\ncolumns:\n  personal: {reservation: recrod}\n", encoding="utf-8")
    monkeypatch.setattr(reconcile, "_link_providers_pack_path", lambda: pack)

    with pytest.raises(ValueError, match="reservations"):
        reconcile._read_link_acquisition_column_reservations()


@pytest.mark.parametrize("setting", [
    {"column": "platinum"},
    {"routes": {"take-it-all": "off"}},
])
def test_a_name_the_pack_does_not_close_fails_when_the_settings_load(setting) -> None:
    """The runtime refuses the same names cellctl does: a name it never heard must not reach a fleet value."""
    with pytest.raises(ValueError, match="link acquisition (column|route)"):
        dataclasses.replace(_cluster_config(), link_acquisition_fleet_default=setting)


def test_the_name_sets_are_the_provider_packs() -> None:
    """cellctl reads the pack's closed names itself (the no-dev runtime cannot import the service); this pins the readers equal."""
    from evermatter import link_providers

    assert reconcile.LINK_ACQUISITION_COLUMNS == frozenset(link_providers.COLUMNS)
    assert reconcile.LINK_ACQUISITION_ROUTES == link_providers.routes()


def test_the_override_states_and_host_rule_are_the_runtime_packs() -> None:
    """The override states and the host-suffix rule are copies of the runtime's; this pins them equal."""
    from evermatter import acquisition_policy, link_providers

    assert reconcile._LINK_ACQUISITION_OVERRIDE_STATES == frozenset(acquisition_policy._OVERRIDE_STATES)
    for name in ("example.com", "sub.example.co.uk", "a-b.example.org", "127.0.0.1"):
        assert reconcile._is_link_acquisition_host_suffix(name) == link_providers.is_host_suffix(name)
    for name in ("localhost", ".example.com", "Example.COM", "a..b", "", "not a host"):
        assert reconcile._is_link_acquisition_host_suffix(name) == link_providers.is_host_suffix(name)


@pytest.mark.parametrize("setting", [
    {"hosts": {"localhost": "off"}},
    {"hosts": {".example.com": "link-only"}},
    {"hosts": {"UPPER.example.com": "off"}},
])
def test_a_host_override_name_that_is_no_suffix_fails_when_the_settings_load(setting) -> None:
    with pytest.raises(ValueError, match="link acquisition host override"):
        dataclasses.replace(_cluster_config(), link_acquisition_fleet_default=setting)
