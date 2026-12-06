"""The cell image floor-raise command (infra/scripts/raise_cell_image_floor.py).

A fake cluster answers the `kubectl` and `helm` calls with the JSON shapes that `kubectl get -o json` returns.
It applies a real JSON merge patch to the record and decides a dry-run Pod create by record membership, so the
tests judge the command by what it changes and what it prints. tests/test_hosted_k3s_admission.py runs the same
command against a real API server."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("raise_cell_image_floor", ROOT / "infra/scripts/raise_cell_image_floor.py")
assert spec and spec.loader
rcf = importlib.util.module_from_spec(spec)
sys.modules["raise_cell_image_floor"] = rcf
spec.loader.exec_module(rcf)
Completed = sys.modules["platform_upgrade"].Completed  # the script imported it

OLD = "ghcr.io/example/cell@sha256:" + "1" * 64  # version 1.2.0
MID = "ghcr.io/example/cell@sha256:" + "2" * 64  # version 1.3.0
NEW = "ghcr.io/example/cell@sha256:" + "3" * 64  # version 1.4.0
FOREIGN = "ghcr.io/example/other@sha256:" + "9" * 64  # not in the record
MANIFEST = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cellctl
  namespace: exomem-cloud
spec:
  template:
    spec:
      containers:
        - name: cellctl
          env:
            - name: CELLCTL_MINIMUM_QUALIFIED_RELEASE
              value: "1.2.0"
"""
DENIAL = (
    'The Pod "cell-image-floor-probe" is invalid: : ValidatingAdmissionPolicy \'exomem-qualified-cell-image\' '
    "with binding 'exomem-qualified-cell-image' denied request: The workload needs an image qualified by the "
    "current cell release floor."
)


def _items(items: list[dict]) -> str:
    return json.dumps({"apiVersion": "v1", "kind": "List", "metadata": {}, "items": items})


def _merge(target: dict, patch: dict) -> dict:
    """RFC 7386, the merge patch that `kubectl patch --type=merge` sends."""
    result = dict(target)
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        elif isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def statefulset(namespace: str, image: str, *, init: str | None = None, replicas: int = 1,
                annotations: dict[str, str] | None = None) -> dict:
    pod = {"containers": [{"name": "cell", "image": image}]}
    if init:
        pod["initContainers"] = [{"name": "cell-init", "image": init}]
    return {"metadata": {"name": "cell", "namespace": namespace, "annotations": annotations or {}},
            "spec": {"replicas": replicas, "template": {"spec": pod}}}


def job(namespace: str, name: str, image: str, *, finished: bool = False) -> dict:
    status = {"conditions": [{"type": "Complete", "status": "True"}]} if finished else {}
    return {"metadata": {"name": name, "namespace": namespace},
            "spec": {"suspend": not finished, "template": {"spec": {"containers": [{"name": "work", "image": image}]}}},
            "status": status}


class Cluster:
    """The answers of one API server, and a log of what the command did to it."""

    def __init__(self) -> None:
        self.record = {"spec": {"floor": "1.2.0", "backupRetentionFloor": "hourly",
                                "images": {OLD: "1.2.0", MID: "1.3.0", NEW: "1.4.0"}}}
        label = {"exomem.io/cloud-cell": "x"}
        self.namespaces = [
            {"metadata": {"name": "exomem-cloud", "labels": {}}},
            {"metadata": {"name": "cell-a", "labels": label}},
            {"metadata": {"name": "scratch-a", "labels": {"exomem.io/scratch-of": "a"}}},
        ]
        self.statefulsets: list[dict] = []
        self.jobs: list[dict] = []
        # What the control database holds; a string is the error that a failed read returns.
        self.targets: dict | str = {"cell_image": None, "desired_images": [], "observed_images": {}, "last_good_image": None}
        self.removed_admitted_for = 0  # dry-run creates of a removed image that the API server still admits
        self.after_patch = lambda: None
        self.calls: list[list[str]] = []
        self.patches: list[dict] = []

    def count(self, *words: str) -> int:
        return sum(all(word in call for word in words) for call in self.calls)

    def __call__(self, argv: list[str], cwd: Path | None, stdin: str | None) -> Completed:
        self.calls.append(argv)
        ok = lambda out="": Completed(0, out)  # noqa: E731
        if argv[0] == "helm":
            return ok(MANIFEST)
        if "validatingadmissionpolicybindings" in argv:
            binding = lambda name, key: {"spec": {"policyName": "exomem-qualified-cell-image", "matchResources": {  # noqa: E731
                "namespaceSelector": {"matchExpressions": [{"key": key, "operator": "Exists"}]}}}, "metadata": {"name": name}}
            other = {"spec": {"policyName": "another-policy"}, "metadata": {"name": "other"}}
            return ok(_items([
                binding("exomem-qualified-cell-image", "exomem.io/cloud-cell"),
                binding("exomem-qualify-scratch-cell-images", "exomem.io/scratch-of"), other]))
        if "namespaces" in argv:
            return ok(_items(self.namespaces))
        if "statefulsets" in argv:
            return ok(_items(self.statefulsets))
        if "jobs" in argv:
            return ok(_items(self.jobs))
        if "cellimagequalification/current" in argv:
            return ok(json.dumps(self.record))
        if "patch" in argv:
            self.patches.append(json.loads(stdin))
            self.record = _merge(self.record, self.patches[-1])
            self.after_patch()
            return ok("cellimagequalification.release.exomem.io/current patched")
        if "create" in argv:
            # A create without the server-side dry run would start a Pod in a tenant namespace.
            assert "--dry-run=server" in argv, argv
            image = json.loads(stdin)["spec"]["containers"][0]["image"]
            if image in self.record["spec"]["images"]:
                return ok("pod/cell-image-floor-probe")
            if self.removed_admitted_for > 0:
                self.removed_admitted_for -= 1
                return ok("pod/cell-image-floor-probe")
            return Completed(1, "", DENIAL)
        if "exec" in argv:
            if isinstance(self.targets, str):
                return Completed(1, "", self.targets)
            # The database read returns only the cells that run an image named after the bootstrap code.
            asked = argv[argv.index("-c") + 2:]
            observed = {cell: image for cell, image in self.targets["observed_images"].items() if image in asked}
            return Completed(0, json.dumps({**self.targets, "observed_images": observed}))
        raise AssertionError(f"the fake cluster does not answer {argv}")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> Cluster:
    # The review has its own tests (test_platform_upgrade.py); here it records the minimum it was given.
    monkeypatch.setattr(rcf, "review_cell_image_qualification", lambda runner, checkout, minimum: print(f"review: floor {minimum}"))
    return Cluster()


def raise_to(cluster: Cluster, floor: str = "1.3.0", clock: Clock | None = None, probe: str | None = None) -> tuple[int, list[str]]:
    clock = clock or Clock()
    return rcf.raise_floor([floor, *(["--probe", probe] if probe else [])], cluster, sleep=clock.sleep, monotonic=clock.monotonic)


def refusal(cluster: Cluster, floor: str = "1.3.0") -> rcf.Refused:
    with pytest.raises(rcf.Refused) as raised:
        raise_to(cluster, floor)
    assert cluster.patches == [], "a refusal must change nothing"
    return raised.value


def test_a_previous_image_annotation_on_a_removed_image_refuses_the_raise(cluster: Cluster) -> None:
    cluster.statefulsets = [statefulset("cell-a", MID, annotations={"exomem.io/previous-image": OLD})]
    refused = refusal(cluster)
    assert refused.message == "the raise to 1.3.0 would remove images that workloads or recoveries still need (references: 1)."
    assert f"cell-a StatefulSet cell: previous-image annotation {OLD} (version 1.2.0)" in refused.details[0]


def test_an_init_container_image_of_a_stopped_cell_refuses_the_raise(cluster: Cluster) -> None:
    cluster.statefulsets = [statefulset("cell-a", MID, init=OLD, replicas=0)]
    assert "init container image" in refusal(cluster).details[0]


def test_an_unfinished_job_refuses_and_a_finished_one_does_not(cluster: Cluster) -> None:
    cluster.jobs = [job("cell-a", "restore-done", OLD, finished=True), job("cell-a", "restore-held", OLD)]
    refused = refusal(cluster)
    assert refused.message.endswith("(references: 1).")
    assert "Job restore-held: unfinished Job container image" in refused.details[0]
    cluster.jobs = [job("cell-a", "restore-done", OLD, finished=True)]
    code, lines = raise_to(cluster)
    assert code == 0 and lines[0].startswith("Raised the cell image floor from 1.2.0 to 1.3.0")


def test_an_image_outside_the_record_is_reported_and_does_not_refuse(cluster: Cluster) -> None:
    cluster.statefulsets = [statefulset("cell-a", FOREIGN)]
    code, lines = raise_to(cluster)
    assert code == 0 and lines[0].startswith("Raised")
    assert any(line.startswith("note: cell-a StatefulSet cell names " + FOREIGN) for line in lines)


def test_a_workload_in_a_namespace_that_no_binding_admits_is_ignored(cluster: Cluster) -> None:
    cluster.statefulsets = [statefulset("exomem-cloud", OLD)]
    assert raise_to(cluster)[0] == 0


def test_the_patch_raises_the_floor_and_deletes_only_the_removed_images(cluster: Cluster) -> None:
    raise_to(cluster)
    assert cluster.patches == [{"spec": {"floor": "1.3.0", "images": {OLD: None}}}]
    assert cluster.record["spec"] == {"floor": "1.3.0", "backupRetentionFloor": "hourly", "images": {MID: "1.3.0", NEW: "1.4.0"}}


def test_enforcement_unconfirmed_when_admission_keeps_admitting_a_removed_image(cluster: Cluster) -> None:
    cluster.removed_admitted_for = 10**6
    clock = Clock()
    code, lines = raise_to(cluster, clock=clock)
    assert code == 2
    assert lines[0].startswith("Record raised, enforcement unconfirmed")
    assert "cell-a: a removed image is still admitted" in lines[1]
    assert clock.now >= rcf.ADMISSION_DEADLINE_SECONDS


def test_a_probe_after_an_unconfirmed_raise_polls_again_and_changes_nothing(cluster: Cluster) -> None:
    cluster.removed_admitted_for = 10**6
    code, lines = raise_to(cluster)
    assert code == 2
    retry = next(line for line in lines if line.startswith("Probe again with: "))
    assert retry.endswith(f"raise_cell_image_floor.py 1.3.0 --probe {OLD}")
    cluster.removed_admitted_for = 0
    code, lines = raise_to(cluster, "1.3.0", probe=OLD)
    assert code == 0 and lines[0].startswith("The floor is 1.3.0. Admission refuses the removed images")
    assert len(cluster.patches) == 1, "a probe must not patch the record again"
    with pytest.raises(rcf.Stop, match="--probe needs"):
        raise_to(cluster, "1.3.0", probe=MID)


def test_the_report_runs_only_after_admission_refuses_the_removed_image(cluster: Cluster) -> None:
    cluster.removed_admitted_for = 3
    code, lines = raise_to(cluster)
    assert code == 0 and "Admission refuses the removed images and admits the kept ones." in lines[0]
    assert "probed with dry-run Pods in: cell-a, scratch-a" in lines
    last_probe = max(index for index, call in enumerate(cluster.calls) if "create" in call)
    report = max(index for index, call in enumerate(cluster.calls) if "statefulsets" in call)
    assert last_probe < report
    assert cluster.removed_admitted_for == 0


def test_a_workload_that_appears_after_the_census_is_listed_as_incomplete(cluster: Cluster) -> None:
    cluster.after_patch = lambda: cluster.jobs.append(job("cell-a", "late-restore", OLD))
    code, lines = raise_to(cluster)
    assert code == 2
    assert lines[0].startswith("Record raised, but workloads or recoveries still name a removed image (references: 1)")
    assert "Next: let the Job finish or delete it." in lines[1]


def test_a_configured_target_below_the_new_floor_is_warned(cluster: Cluster) -> None:
    cluster.targets.update(cell_image=OLD, desired_images=[NEW])
    code, lines = raise_to(cluster)
    assert code == 0
    assert [line for line in lines if line.startswith("warning:")] == [
        f"warning: the fleet cell image {OLD} (version 1.2.0) is below the new floor. A cell that has never served "
        "starts on its target, and admission would refuse it. Move the target to a kept image first."]


def test_a_cell_without_a_statefulset_that_last_ran_a_removed_image_is_warned(cluster: Cluster) -> None:
    # Namespace names follow the cell id (exo-cell-<id>). A cell with a StatefulSet is covered by the census.
    label = {"exomem.io/cloud-cell": "x"}
    cluster.namespaces += [{"metadata": {"name": "exo-cell-gone", "labels": label}},
                           {"metadata": {"name": "exo-cell-live", "labels": label}}]
    cluster.statefulsets.append(statefulset("exo-cell-live", NEW))
    cluster.targets["observed_images"] = {"gone": OLD, "live": OLD, "fine": NEW}
    code, lines = raise_to(cluster)
    assert code == 0
    assert [line for line in lines if line.startswith("warning:")] == [
        f"warning: cell gone last ran {OLD} (version 1.2.0), which is below the new floor, and no StatefulSet of it is "
        "in the census. cellctl restarts it on that image, and admission would refuse it. Let cellctl recreate the "
        "StatefulSet and move the cell onto a kept image first."]


def test_a_last_good_image_below_the_new_floor_is_warned(cluster: Cluster) -> None:
    cluster.targets.update(last_good_image=OLD)
    code, lines = raise_to(cluster)
    assert code == 0
    assert [line for line in lines if line.startswith("warning:")] == [
        f"warning: the rollout's last good image {OLD} (version 1.2.0) is below the new floor. A cell that has never "
        "served starts on it while the rollout is paused, and admission would refuse it. Move the fleet cell image to "
        "a kept image, and let one cell become ready on it, first."]


def test_the_database_warnings_stay_in_the_report_when_the_raise_ends_with_work_left(cluster: Cluster) -> None:
    cluster.targets.update(last_good_image=OLD)
    cluster.after_patch = lambda: cluster.jobs.append(job("cell-a", "late-restore", OLD))
    code, lines = raise_to(cluster)
    assert code == 2
    assert any(line.startswith("warning: the rollout's last good image") for line in lines)


def test_targets_that_cannot_be_read_are_reported_as_unknown(cluster: Cluster) -> None:
    cluster.targets = "error: unable to upgrade connection"
    code, lines = raise_to(cluster)
    assert code == 0
    assert any(line.startswith("warning: the configured targets are unknown") for line in lines)


def test_a_raise_that_removes_every_image_refuses_and_names_the_wait(cluster: Cluster) -> None:
    with pytest.raises(rcf.Stop, match="wait for the release verifier"):
        raise_to(cluster, "1.5.0")
    assert cluster.patches == []


def test_each_kind_is_listed_once_however_many_cells_run(cluster: Cluster) -> None:
    for number in range(5):
        cluster.namespaces.append({"metadata": {"name": f"cell-{number}", "labels": {"exomem.io/cloud-cell": "x"}}})
        cluster.statefulsets.append(statefulset(f"cell-{number}", MID))
    raise_to(cluster)
    # The census and the final report list each kind once, and pass a page size to the API server.
    assert (cluster.count("statefulsets"), cluster.count("jobs"), cluster.count("namespaces")) == (2, 2, 2)
    assert all("--chunk-size=500" in call for call in cluster.calls if "statefulsets" in call)


def test_a_record_restored_below_the_configured_minimum_is_raised_to_it(monkeypatch: pytest.MonkeyPatch) -> None:
    # An etcd snapshot restore can leave the record below the platform's configured minimum (1.2.0 in MANIFEST).
    seen = []
    monkeypatch.setattr(rcf, "review_cell_image_qualification", lambda runner, checkout, minimum: seen.append(minimum))
    cluster = Cluster()
    cluster.record["spec"]["floor"] = "1.1.0"
    code, lines = raise_to(cluster, "1.2.0")
    assert code == 0
    assert seen == ["1.1.0"], "the review must accept the record that it exists to repair"
    assert cluster.patches[0]["spec"]["floor"] == "1.2.0"
    assert not [line for line in lines if line.startswith("warning:")]


def test_a_floor_below_the_configured_minimum_is_raised_with_a_warning(cluster: Cluster) -> None:
    cluster.record["spec"]["floor"] = "1.0.0"
    code, lines = raise_to(cluster, "1.1.0")
    assert code == 0
    assert [line for line in lines if line.startswith("warning:")] == [
        "warning: the floor 1.1.0 stays below the configured minimum 1.2.0. The next platform upgrade will stop until "
        "you raise the floor to 1.2.0 or higher."]


def test_the_first_output_line_is_the_outcome(cluster: Cluster, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    cluster.statefulsets = [statefulset("cell-a", MID, annotations={"exomem.io/previous-image": OLD})]
    monkeypatch.setattr(rcf, "subprocess_runner", cluster)
    monkeypatch.setattr(sys, "argv", ["raise_cell_image_floor.py", "1.3.0"])
    assert rcf.main() == 1
    first, *rest = capsys.readouterr().out.splitlines()
    assert first == ("Refused: the raise to 1.3.0 would remove images that workloads or recoveries still need "
                     "(references: 1). Nothing changed.")
    assert rest[-1].startswith("If this list keeps changing, scale cellctl to 0")
