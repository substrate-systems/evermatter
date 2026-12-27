"""read-public-pages-through-one-door D7: only the cells that the operator lists may ask the broker for public pages."""

from __future__ import annotations

import dataclasses
import json

import pytest
import yaml

from cellctl import main, reconcile
from cellctl.manifests import render_statefulset
from cellctl.state import CellRow

from .test_manifests import _spec
from .test_platform_chart_headers import (
    ARTIFACT_BROKER_ARGS,
    CLOSED_WORKLOAD_ARGS,
    HELM,
    _find,
    _helm_template,
    _helm_template_result,
    _public_key_pem,
)
from .test_reconcile import _cluster_config, _secrets_config, tenant_uuid

READER = "aaaaaaaaaaaaaaaa"
OTHER = "bbbbbbbbbbbbbbbb"
BROKER = "http://10.43.0.25:8767"
SETTING = "EVERMATTER_CLOUD_PAGE_READS"
STORAGE = ("--set-string", "artifactBroker.pageReads.state.storageClassName=encrypted")
READS = (*ARTIFACT_BROKER_ARGS, *STORAGE, "--set-json", f'artifactBroker.pageReads.cellIds=["{READER}"]')
needs_helm = pytest.mark.skipif(HELM is None, reason="helm binary not on PATH")


def _digest(cell_id: str, config: reconcile.ClusterConfig) -> str:
    row = CellRow(cell_id=cell_id, tenant_id=tenant_uuid(cell_id), storage_gib=10,
                  rollout_priority=1, desired_state="running", desired_image=None, generation=1)
    return reconcile._compute_render_digest(row, config, _secrets_config())


def _env(cell_id: str, config: reconcile.ClusterConfig) -> dict[str, str | None]:
    spec = _spec(cell_id=cell_id, page_reads=config.page_reads_for_cell(cell_id))
    env = render_statefulset(spec)["spec"]["template"]["spec"]["containers"][0]["env"]
    return {entry["name"]: entry.get("value") for entry in env}


def test_only_a_listed_cell_gets_the_setting_and_restarts(monkeypatch) -> None:
    for name, value in {
        "CELLCTL_B2_BUCKET_NAME": "bucket", "CELLCTL_B2_ENDPOINT": "https://s3.example",
        "CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME": "backup-bucket", "CELLCTL_CELL_DATA_STAGING_BUCKET_NAME": "staging-bucket",
        "CELLCTL_CELL_DATA_ENDPOINT": "https://s3.cell-data.example",
        "CELLCTL_ARTIFACT_BROKER_URL": BROKER, "CELLCTL_ARTIFACT_BROKER_CELL_IDS": json.dumps([READER, OTHER]),
        "CELLCTL_PAGE_READ_CELL_IDS": json.dumps([READER]),
    }.items():
        monkeypatch.setenv(name, value)
    listed = main.build_cluster_config()
    unlisted = dataclasses.replace(listed, page_read_cell_ids=())

    assert _env(READER, listed)[SETTING] == "1"
    assert SETTING not in _env(OTHER, listed) and SETTING not in _env(READER, unlisted)
    assert _digest(READER, listed) != _digest(READER, unlisted)
    assert _digest(OTHER, listed) == _digest(OTHER, unlisted)

    monkeypatch.setenv("CELLCTL_ARTIFACT_BROKER_ALL_CELLS", "true")
    monkeypatch.setenv("CELLCTL_PAGE_READ_ALL_CELLS", "true")
    assert _env(OTHER, main.build_cluster_config())[SETTING] == "1"


@pytest.mark.parametrize("selection", [
    {"page_read_cell_ids": (OTHER,)},
    {"page_read_cell_ids": (READER, READER)},
    {"page_read_cell_ids": ("Not-A-Cell",), "artifact_broker_all_cells": True},
    {"page_read_all_cells": True},
])
def test_a_cell_without_the_broker_cannot_be_listed(selection) -> None:
    with pytest.raises(ValueError, match="page read selection"):
        dataclasses.replace(_cluster_config(), **{
            "artifact_broker_url": BROKER, "artifact_broker_cell_ids": (READER,), **selection})


@needs_helm
def test_the_chart_adds_nothing_while_no_cell_is_listed() -> None:
    documents = _helm_template(*ARTIFACT_BROKER_ARGS)
    broker = _find(documents, "Deployment", "exomem-artifact-broker")["spec"]["template"]["spec"]
    assert not any("PAGE_READS" in e["name"] or "SCRAPECREATORS" in e["name"] for e in broker["containers"][0]["env"])
    assert not any("page-reads" in doc["metadata"]["name"] for doc in documents)


@needs_helm
def test_the_broker_gets_the_settings_a_kept_volume_and_the_key_by_reference() -> None:
    documents = _helm_template(*READS, "--set", "artifactBroker.pageReads.limits.month_credits=3")
    settings = _find(documents, "ConfigMap", "exomem-artifact-broker-page-reads")
    assert json.loads(settings["data"]["settings.json"]) == {
        "cell_ids": [READER], "all_cells": False, "limits": {"month_credits": 3}}
    claim = _find(documents, "PersistentVolumeClaim", "exomem-artifact-broker-page-reads")
    assert claim["metadata"]["annotations"] == {"helm.sh/resource-policy": "keep"}
    assert claim["spec"]["storageClassName"] == "encrypted"

    pod = _find(documents, "Deployment", "exomem-artifact-broker")["spec"]["template"]["spec"]
    container, = pod["containers"]
    env = {e["name"]: e for e in container["env"]}
    mounts = {m["name"]: m for m in container["volumeMounts"]}
    assert env["EVERMATTER_ARTIFACT_BROKER_PAGE_READS"]["value"] == mounts["page-reads-settings"]["mountPath"] + "/settings.json"
    # A subPath mount never sees a changed ConfigMap, and a removed cell must stop without a restart.
    assert "subPath" not in mounts["page-reads-settings"] and mounts["page-reads-settings"]["readOnly"] is True
    assert env["EVERMATTER_ARTIFACT_BROKER_PAGE_READS_LEDGER"]["value"].startswith(mounts["page-reads-state"]["mountPath"] + "/")
    assert {v["name"]: v for v in pod["volumes"]}["page-reads-state"]["persistentVolumeClaim"]["claimName"] == claim["metadata"]["name"]
    # The key is a reference, and only the broker has it.
    assert env["EVERMATTER_SCRAPECREATORS_API_KEY"] == {"name": "EVERMATTER_SCRAPECREATORS_API_KEY", "valueFrom": {
        "secretKeyRef": {"name": "exomem-page-reads-key", "key": "api-key", "optional": True}}}
    named = [doc["metadata"]["name"] for doc in documents if "exomem-page-reads-key" in yaml.safe_dump(doc)]
    assert named == ["exomem-artifact-broker"]

    controller = _find(documents, "Deployment", "cellctl")["spec"]["template"]["spec"]["containers"][0]
    selected = {e["name"]: e.get("value") for e in controller["env"]}
    assert json.loads(selected["CELLCTL_PAGE_READ_CELL_IDS"]) == [READER]
    assert "CELLCTL_PAGE_READ_ALL_CELLS" not in selected


@needs_helm
def test_the_admission_policy_admits_the_cell_setting_with_one_value_only() -> None:
    documents = _helm_template(
        *CLOSED_WORKLOAD_ARGS, *READS, "--set", "cloudGateway.artifactTransportEnabled=true",
        "--set-json", f"cellOperations.proofPublicKeys={json.dumps([_public_key_pem()])}",
        "--set-json", f"cellOperations.grantPublicKeys={json.dumps([_public_key_pem()])}")
    policy = _find(documents, "ValidatingAdmissionPolicy", "exomem-cellctl-scope")
    variables = {v["name"]: v["expression"] for v in policy["spec"]["variables"]}
    assert f"'{SETTING}'" in variables["servingEnvironment"]
    assert f"'{SETTING}': '1'" in variables["servingPaths"]


@needs_helm
@pytest.mark.parametrize(("arguments", "message"), [
    ((*ARTIFACT_BROKER_ARGS, *STORAGE, "--set-json", f'artifactBroker.pageReads.cellIds=["{OTHER}"]'), "artifactBroker.cellIds does not"),
    ((*READS, "--set", "artifactBroker.pageReads.allCells=true"), "needs artifactBroker.allCells"),
    ((*READS, "--set-string", "artifactBroker.pageReads.state.storageClassName="), "no default class"),
    ((*READS, "--set-string", "artifactBroker.pageReads.limits.month_credits=many"), "want integer"),
    ((*READS, "--set-string", "artifactBroker.pageReads.apiKey=x"), "apiKey"),
])
def test_the_chart_refuses_a_selection_that_cannot_work(arguments, message) -> None:
    result = _helm_template_result(*arguments)
    assert result.returncode != 0 and message in result.stderr
