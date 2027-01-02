"""The documents of an item removal: what each phase can read, write and reach."""

from __future__ import annotations

import json

import pytest

from cellctl import item_removal, manifests
from cellctl.manifests import CellManifestSpec

RUN = "0a1b2c3d"
SPEC = CellManifestSpec(cell_id="aaaaaaaaaaaaaaaa", image="registry.example/cell@sha256:" + "a" * 64, replicas=1,
                        read_only=False, storage_gib=5, storage_class="a-class", enforce_pod_templates=True)
PHASES = (*item_removal.DATA_PHASES, *item_removal.REPOSITORY_PHASES)


def pod_of(phase: str) -> dict:
    return job_of(phase)["spec"]["template"]["spec"]


def job_of(phase: str) -> dict:
    return item_removal.render_job(SPEC, phase, RUN, bucket_name="bucket", endpoint="https://store.example",
                                   data_claim="cell-data")


@pytest.mark.parametrize("phase", PHASES)
def test_no_word_of_the_account_reaches_the_nodes_disk_or_the_network(phase):
    """Defect: a temporary file on the node outlives the run, or a phase that reads the account can send it away."""
    job, pod = job_of(phase), pod_of(phase)
    assert all(each["emptyDir"]["medium"] == "Memory" for each in pod["volumes"] if "emptyDir" in each)
    (container,) = pod["containers"]
    assert container["securityContext"]["readOnlyRootFilesystem"]
    assert container["command"][-3:] == ["exomem", "cell-remove", phase], "a value would show in the pod"
    reads = phase in item_removal.DATA_PHASES
    labels = job["spec"]["template"]["metadata"]["labels"]
    assert (manifests.JOB_KIND_LABEL in labels) is not reads, "that label opens the way to the object store"
    assert ("secretKeyRef" in json.dumps(container["env"])) is not reads
    assert any("persistentVolumeClaim" in each for each in pod["volumes"]) is reads


def writable(phase: str) -> set[str]:
    return {each["mountPath"] for each in pod_of(phase)["containers"][0]["volumeMounts"] if not each.get("readOnly")}


def test_each_phase_writes_only_what_it_makes():
    """Defect: a phase can change the volume that is the way back."""
    memory, scratch = {"/tmp", "/cache"}, {"/removal"}
    assert {phase: writable(phase) for phase in PHASES} == {
        "plan": memory | scratch | {"/out"}, "apply": memory | scratch | {"/new"}, "verify": memory | scratch,
        "restored": memory | scratch, "older": memory, "prune": memory}


@pytest.mark.parametrize(("phase", "read_only"), [("plan", False), ("verify", False), ("apply", True)])
def test_a_phase_beside_the_serving_cell_shares_its_mount(phase, read_only):
    """Defect: the driver refuses a read-only mount of a volume that the cell has open, so the plan never started."""
    [data] = [each for each in pod_of(phase)["volumes"] if each["name"] == "data"]
    assert data["persistentVolumeClaim"] == {"claimName": "cell-data", "readOnly": read_only}
    assert "/data" not in writable(phase)


def test_a_claim_of_the_run_is_like_the_cells_own():
    """Defect: the new volume has another key or another class, and the cell ends on a weaker disk than it had."""
    mine, cells = item_removal.render_claim(SPEC, "clean", RUN), manifests.render_pvc(SPEC)
    assert mine["spec"] == cells["spec"] and mine["metadata"]["name"] == f"item-removal-clean-{RUN}"
    assert "annotations" not in mine["metadata"], "nothing keeps a volume of the run"


def test_the_quota_has_room_for_the_claims_of_a_run():
    before, after = (render(SPEC)["spec"]["hard"] for render in (manifests.render_resource_quota, item_removal.render_quota))
    assert int(after["persistentvolumeclaims"]) == int(before["persistentvolumeclaims"]) + 2
    assert int(after["requests.storage"][:-2]) == int(before["requests.storage"][:-2]) + 10
    assert {key: value for key, value in after.items() if "persistent" not in key and "storage" not in key} == {
        key: value for key, value in before.items() if "persistent" not in key and "storage" not in key}


@pytest.mark.parametrize("make", [
    lambda: item_removal.name_of("plan", "../run"), lambda: item_removal.command_of("expire"),
    lambda: item_removal.render_job(SPEC, "apply", RUN, bucket_name="bucket", endpoint="https://store.example"),
])
def test_a_wrong_name_makes_no_document(make):
    with pytest.raises(ValueError):
        make()
