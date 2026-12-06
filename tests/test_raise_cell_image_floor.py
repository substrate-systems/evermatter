"""The cell image floor-raise command (infra/scripts/raise_cell_image_floor.py).

A fake cluster answers the `kubectl` and `helm` calls with the JSON shapes that `kubectl get -o json` returns.
It applies the command's patch to the record and decides a dry-run Pod create by record membership, so the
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


def tagged(image: str, release: str) -> dict[str, str]:
    """The image history's row for an image: its digest and its release tag."""
    return {image.rsplit("@", 1)[1]: release}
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
# The live cellctl Deployment, scaled to 0 as the runbook's escalation leaves it.
DEPLOYMENT = {"spec": {"replicas": 0, "template": {
    "metadata": {"labels": {"app.kubernetes.io/name": "cellctl", "app.kubernetes.io/part-of": "exomem-cloud"}},
    "spec": {"serviceAccountName": "cellctl", "terminationGracePeriodSeconds": 30,
             "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
             "containers": [{"name": "cellctl", "image": "ghcr.io/example/cellctl@sha256:" + "c" * 64, "args": ["serve"],
                             "env": [{"name": "CELLCTL_DATABASE_DSN",
                                      "valueFrom": {"secretKeyRef": {"name": "cellctl-db", "key": "dsn"}}}],
                             "ports": [{"name": "http", "containerPort": 8080}],
                             "readinessProbe": {"httpGet": {"path": "/ready", "port": "http"}},
                             "securityContext": {"allowPrivilegeEscalation": False}}]}}}}
DENIAL = (
    'The Pod "cell-image-floor-probe" is invalid: : ValidatingAdmissionPolicy \'exomem-qualified-cell-image\' '
    "with binding 'exomem-qualified-cell-image' denied request: The workload needs an image qualified by the "
    "current cell release floor."
)


def _items(items: list[dict]) -> str:
    return json.dumps({"apiVersion": "v1", "kind": "List", "metadata": {}, "items": items})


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
        self.targets: dict | str = {"cell_image": None, "desired_images": [], "observed_images": {}, "last_good_image": None,
                                    "image_releases": {}}
        # The API server reads a raised record late. For this many dry-run creates it still judges by the record from
        # before the patch, and an image outside that record is refused as it always is.
        self.stale_for = 0
        self.stale_images: set[str] = set()
        self.after_patch = lambda: None
        self.calls: list[list[str]] = []
        self.patches: list[dict] = []
        self.created_in: list[str] = []  # the namespace of each dry-run create
        self.read_pods: list[dict] = []  # each one-off Pod that read the control database
        self.deleted: list[str] = []  # each Pod the command deleted
        self.ended: dict[str, str] = {}  # namespace -> "gone" or "terminating", as the API server shows it now
        self.patch_error: str | None = None  # the patch call fails with this; the record changes only if patch_applies
        self.patch_applies = False
        self.record_unreadable_after_patch = False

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
        if argv[:3] == ["kubectl", "get", "namespace"]:
            state = self.ended.get(argv[3])
            if state == "gone":  # --ignore-not-found prints nothing
                return ok()
            metadata = {"name": argv[3], **({"deletionTimestamp": "2026-12-06T00:00:00Z"} if state else {})}
            return ok(json.dumps({"metadata": metadata}))
        if "namespaces" in argv:
            return ok(_items(self.namespaces))
        if "statefulsets" in argv:
            return ok(_items(self.statefulsets))
        if "jobs" in argv:
            return ok(_items(self.jobs))
        if "cellimagequalification/current" in argv:
            if self.record_unreadable_after_patch and self.patches:
                return Completed(1, "", "error: etcdserver: request timed out")
            return ok(json.dumps(self.record))
        if "patch" in argv:
            self.patches.append(json.loads(stdin))
            if self.patch_error is None or self.patch_applies:
                self.stale_images = set(self.record["spec"]["images"])
                change = self.patches[-1]["spec"]
                self.record["spec"]["floor"] = change["floor"]
                for image in change["images"]:  # the command deletes each removed image with a null
                    self.record["spec"]["images"].pop(image)
                self.after_patch()
            if self.patch_error is not None:
                return Completed(1, "", self.patch_error)
            return ok("cellimagequalification.release.exomem.io/current patched")
        if "deployment" in argv:
            return ok(json.dumps(DEPLOYMENT))
        if "create" in argv and "--dry-run=server" not in argv:
            assert argv[argv.index("--namespace") + 1] == "exomem-cloud", "a one-off Pod belongs in the platform namespace"
            self.read_pods.append(json.loads(stdin))
            return ok("pod/cell-image-floor-read-x1")
        if "pod" in argv and "get" in argv:
            return ok("Failed" if isinstance(self.targets, str) else "Succeeded")
        if "logs" in argv:
            if isinstance(self.targets, str):
                return ok(self.targets)
            # The Pod's bootstrap lists only the cells that run an image outside the kept ones in its arguments.
            kept = set(self.read_pods[-1]["spec"]["containers"][0]["command"][3:])
            observed = {cell: image for cell, image in self.targets["observed_images"].items() if image not in kept}
            return ok(json.dumps({**self.targets, "observed_images": observed}))
        if "delete" in argv:
            self.deleted.append(argv[argv.index("delete") + 2])
            return ok()
        if "create" in argv:
            # A create without the server-side dry run would start a Pod in a tenant namespace.
            assert "--dry-run=server" in argv, argv
            pod = json.loads(stdin)
            namespace, image = pod["metadata"]["namespace"], pod["spec"]["containers"][0]["image"]
            self.created_in.append(namespace)
            if self.ended.get(namespace) == "gone":
                return Completed(1, "", f'namespaces "{namespace}" not found')
            if self.ended.get(namespace) == "terminating":
                return Completed(1, "", f"unable to create new content in namespace {namespace} because it is being terminated")
            if image in self.record["spec"]["images"]:
                return ok("pod/cell-image-floor-probe")
            if self.stale_for > 0 and image in self.stale_images:
                self.stale_for -= 1
                return ok("pod/cell-image-floor-probe")
            return Completed(1, "", DENIAL)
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
    assert "1.3.0" in refused.message and "references: 1" in refused.message
    assert all(fact in refused.details[0] for fact in ("cell-a", "StatefulSet cell", "previous-image annotation", OLD, "1.2.0"))


def test_an_init_container_image_of_a_stopped_cell_refuses_the_raise(cluster: Cluster) -> None:
    cluster.statefulsets = [statefulset("cell-a", MID, init=OLD, replicas=0)]
    assert "init container image" in refusal(cluster).details[0]


def test_an_unfinished_job_refuses_and_a_finished_one_does_not(cluster: Cluster) -> None:
    cluster.jobs = [job("cell-a", "restore-done", OLD, finished=True), job("cell-a", "restore-held", OLD)]
    refused = refusal(cluster)
    assert "references: 1" in refused.message
    assert "Job restore-held" in refused.details[0] and "unfinished Job" in refused.details[0]
    cluster.jobs = [job("cell-a", "restore-done", OLD, finished=True)]
    code, lines = raise_to(cluster)
    assert code == 0 and lines[0].startswith("Raised the cell image floor from 1.2.0 to 1.3.0")


def test_an_image_outside_the_record_is_reported_and_does_not_refuse(cluster: Cluster) -> None:
    cluster.statefulsets = [statefulset("cell-a", FOREIGN)]
    code, lines = raise_to(cluster)
    assert code == 0 and lines[0].startswith("Raised")
    assert any(line.startswith("note:") and "cell-a" in line and FOREIGN in line for line in lines)


def test_a_workload_in_a_namespace_that_no_binding_admits_is_ignored(cluster: Cluster) -> None:
    cluster.statefulsets = [statefulset("exomem-cloud", OLD)]
    assert raise_to(cluster)[0] == 0


def test_enforcement_unconfirmed_when_admission_keeps_admitting_a_removed_image(cluster: Cluster) -> None:
    cluster.stale_for = 10**6
    clock = Clock()
    code, lines = raise_to(cluster, clock=clock)
    assert code == 2
    assert lines[0].startswith("Record raised, enforcement unconfirmed")
    assert "cell-a" in lines[1] and "still admitted" in lines[1]
    assert clock.now >= rcf.ADMISSION_DEADLINE_SECONDS


def test_a_probe_after_an_unconfirmed_raise_polls_again_and_changes_nothing(cluster: Cluster) -> None:
    cluster.stale_for = 10**6
    code, lines = raise_to(cluster)
    assert code == 2
    retry = next(line for line in lines if line.startswith("Probe again with: "))
    assert retry.endswith(f"raise_cell_image_floor.py 1.3.0 --probe {OLD}")
    cluster.stale_for = 0
    code, lines = raise_to(cluster, "1.3.0", probe=OLD)
    assert code == 0 and lines[0].startswith("The floor is 1.3.0")
    assert len(cluster.patches) == 1, "a probe must not patch the record again"
    with pytest.raises(rcf.Stop, match="--probe needs"):
        raise_to(cluster, "1.3.0", probe=MID)


def test_a_workload_that_appears_after_the_census_is_listed_as_incomplete(cluster: Cluster) -> None:
    cluster.after_patch = lambda: cluster.jobs.append(job("cell-a", "late-restore", OLD))
    code, lines = raise_to(cluster)
    assert code == 2
    assert lines[0].startswith("Record raised, but workloads or recoveries still name a removed image")
    assert "references: 1" in lines[0] and "Job late-restore" in lines[1]


def test_a_configured_target_below_the_new_floor_is_warned(cluster: Cluster) -> None:
    cluster.targets.update(cell_image=OLD, desired_images=[NEW])
    code, lines = raise_to(cluster)
    assert code == 0
    (warning,) = [line for line in lines if line.startswith("warning:")]
    assert "fleet cell image" in warning and OLD in warning and "1.2.0" in warning


def test_a_cell_without_a_statefulset_that_last_ran_a_removed_image_is_warned(cluster: Cluster) -> None:
    # Namespace names follow the cell id (exo-cell-<id>). A cell with a StatefulSet is covered by the census.
    label = {"exomem.io/cloud-cell": "x"}
    cluster.namespaces += [{"metadata": {"name": "exo-cell-gone", "labels": label}},
                           {"metadata": {"name": "exo-cell-live", "labels": label}}]
    cluster.statefulsets.append(statefulset("exo-cell-live", NEW))
    cluster.targets["observed_images"] = {"gone": OLD, "live": OLD, "fine": NEW}
    code, lines = raise_to(cluster)
    assert code == 0
    (warning,) = [line for line in lines if line.startswith("warning:")]
    assert "cell gone" in warning and OLD in warning and "StatefulSet" in warning


def test_a_last_good_image_below_the_new_floor_is_warned(cluster: Cluster) -> None:
    cluster.targets.update(last_good_image=OLD)
    code, lines = raise_to(cluster)
    assert code == 0
    (warning,) = [line for line in lines if line.startswith("warning:")]
    assert "last good image" in warning and OLD in warning and "1.2.0" in warning


def test_the_database_warnings_stay_in_the_report_when_the_raise_ends_with_work_left(cluster: Cluster) -> None:
    cluster.targets.update(last_good_image=OLD)
    cluster.after_patch = lambda: cluster.jobs.append(job("cell-a", "late-restore", OLD))
    code, lines = raise_to(cluster)
    assert code == 2
    assert any(line.startswith("warning:") and "last good image" in line for line in lines)


def test_targets_that_cannot_be_read_are_reported_as_unknown_with_the_manual_check(cluster: Cluster) -> None:
    cluster.targets = "asyncpg.exceptions.ConnectionDoesNotExistError"
    code, lines = raise_to(cluster)
    assert code == 0
    (warning,) = [line for line in lines if line.startswith("warning:")]
    assert "unknown" in warning and "ConnectionDoesNotExistError" in warning
    assert "docs/runbooks/cloud-platform-deploy.md" in warning, "the warning names the manual check"
    assert len(cluster.deleted) == len(cluster.read_pods) > 0, "a failed read still deletes its Pod"


def test_the_database_is_read_by_a_one_off_pod_built_from_the_live_deployment(cluster: Cluster) -> None:
    cluster.targets.update(last_good_image=OLD)
    code, lines = raise_to(cluster)
    assert code == 0
    pod, template = cluster.read_pods[0], DEPLOYMENT["spec"]["template"]
    container, declared = pod["spec"]["containers"][0], template["spec"]["containers"][0]
    # The NetworkPolicy that lets cellctl reach the database selects these labels and this identity.
    assert pod["metadata"]["labels"] == template["metadata"]["labels"]
    assert pod["spec"]["serviceAccountName"] == "cellctl" and pod["spec"]["securityContext"] == template["spec"]["securityContext"]
    assert (container["image"], container["env"], container["securityContext"]) == (
        declared["image"], declared["env"], declared["securityContext"])
    assert pod["spec"]["restartPolicy"] == "Never" and not {"args", "ports", "readinessProbe"} & set(container)
    assert container["command"][3:] == sorted([MID, NEW]), "the Pod receives the images that the record keeps"
    assert len(cluster.read_pods) == len(cluster.deleted) == 2, "one read before the patch and one for the report, each deleted"
    assert not any("exec" in call or "scale" in call for call in cluster.calls), "the read needs no cellctl replica"
    assert len([line for line in lines if line.startswith("warning:")]) == 1, "the second read adds only what is new"


@pytest.mark.parametrize("probe", [None, OLD])
def test_a_rerun_and_a_probe_warn_about_a_database_image_that_the_record_does_not_hold(cluster: Cluster, probe: str | None) -> None:
    assert raise_to(cluster)[0] == 0
    cluster.targets.update(cell_image=MID, last_good_image=OLD, image_releases=tagged(OLD, "v1.2.0"))
    code, lines = raise_to(cluster, probe=probe)
    assert code == 0
    (warning,) = [line for line in lines if line.startswith("warning:")]
    assert "last good image" in warning and OLD in warning and "not in the record" in warning and "1.2.0" in warning


def test_a_rerun_at_the_held_floor_lists_a_recent_unrecorded_image_as_a_note_not_a_blocker(cluster: Cluster) -> None:
    assert raise_to(cluster)[0] == 0
    cluster.statefulsets = [statefulset("cell-a", FOREIGN)]
    cluster.targets.update(cell_image=FOREIGN, image_releases=tagged(FOREIGN, "v1.4.0"))
    # A release at or above the floor that the verifier has not recorded yet waits for qualification.
    code, lines = raise_to(cluster, probe=OLD)
    assert code == 0 and lines[0].startswith("The floor is 1.3.0")
    assert not any(line.startswith("warning:") for line in lines)
    assert any(line.startswith("note:") and "cell-a" in line and FOREIGN in line for line in lines)
    (waiting,) = [line for line in lines if line.startswith("note: the fleet cell image")]
    assert "release verifier" in waiting and "kept image" not in waiting


def test_a_rerun_at_the_held_floor_refuses_a_workload_on_an_image_below_the_floor(cluster: Cluster) -> None:
    assert raise_to(cluster)[0] == 0
    cluster.statefulsets = [statefulset("cell-a", OLD)]
    cluster.targets.update(image_releases=tagged(OLD, "v1.2.0"))
    code, lines = raise_to(cluster)
    assert code == 2 and lines[0].startswith("Record raised, but workloads or recoveries still name a removed image")
    assert "cell-a" in lines[1] and OLD in lines[1] and "version 1.2.0" in lines[1]


@pytest.mark.parametrize("history", ["no release", "unreadable"])
def test_a_rerun_counts_an_image_of_unknown_release_as_removed_and_says_so(cluster: Cluster, history: str) -> None:
    assert raise_to(cluster)[0] == 0
    cluster.statefulsets = [statefulset("cell-a", FOREIGN)]
    if history == "unreadable":
        cluster.targets = "asyncpg.exceptions.ConnectionDoesNotExistError"
    code, lines = raise_to(cluster)
    assert code == 2 and lines[0].startswith("Record raised, but workloads or recoveries still name a removed image")
    assert "release unknown, treated as removed" in lines[1]
    if history == "unreadable":
        assert any("counts as removed" in line and "unknown" in line for line in lines)


def test_a_rerun_never_probes_with_an_image_of_unknown_release(cluster: Cluster) -> None:
    # The database names an image that no record holds and the history cannot date. Every record refuses it, so its
    # refusal would prove nothing about the raised record: the run reports the image and asks for --probe instead.
    assert raise_to(cluster)[0] == 0
    cluster.targets.update(last_good_image=FOREIGN)
    created = len(cluster.created_in)
    code, lines = raise_to(cluster)
    assert code == 2 and lines[0].startswith("Record raised, enforcement of the removed set unconfirmed")
    assert any(line.startswith("warning:") and FOREIGN in line and "no known release" in line for line in lines)
    assert len(cluster.created_in) == created, "no dry-run create may run for an unprobeable image"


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
    (warning,) = [line for line in lines if line.startswith("warning:")]
    assert "1.1.0" in warning and "1.2.0" in warning and "minimum" in warning


@pytest.mark.parametrize("state", ["gone", "terminating"])
def test_a_probe_moves_to_the_next_namespace_when_one_ends_after_the_census(cluster: Cluster, state: str) -> None:
    cluster.namespaces.append({"metadata": {"name": "cell-b", "labels": {"exomem.io/cloud-cell": "x"}}})
    cluster.after_patch = lambda: cluster.ended.update({"cell-a": state})
    code, lines = raise_to(cluster)
    assert code == 0
    probed = next(line for line in lines if line.startswith("probed with dry-run Pods in:"))
    assert "cell-b" in probed and "cell-a" not in probed


def test_a_namespace_being_deleted_at_the_census_is_not_probed(cluster: Cluster) -> None:
    label = {"exomem.io/cloud-cell": "x"}
    cluster.namespaces.append({"metadata": {"name": "a-ending", "labels": label, "deletionTimestamp": "2026-12-06T00:00:00Z"}})
    code, _ = raise_to(cluster)
    assert code == 0
    assert "a-ending" not in cluster.created_in and "cell-a" in cluster.created_in


def test_a_binding_whose_namespaces_all_ended_is_reported_unconfirmed_not_enforced(cluster: Cluster) -> None:
    cluster.after_patch = lambda: cluster.ended.update({"cell-a": "gone"})
    code, lines = raise_to(cluster)
    assert code == 2
    assert lines[0].startswith("Record raised, enforcement unconfirmed")
    assert "cell-a" in lines[1]


def test_a_patch_the_server_applied_despite_a_failed_call_continues_to_the_admission_poll(cluster: Cluster) -> None:
    cluster.patch_error, cluster.patch_applies = "error: context deadline exceeded", True
    code, lines = raise_to(cluster)
    assert code == 0 and lines[0].startswith("Raised the cell image floor")
    assert any("context deadline exceeded" in line for line in lines), "the failed call stays visible"
    assert cluster.created_in, "the admission poll must run"


def test_a_failed_patch_that_the_record_does_not_show_reports_what_the_record_holds(cluster: Cluster) -> None:
    cluster.patch_error = "error: the server is currently unable to handle the request"
    with pytest.raises(rcf.Stop) as stopped:
        raise_to(cluster)
    assert "still holds floor 1.2.0" in stopped.value.message
    assert cluster.created_in == [], "no admission poll runs for a raise that did not happen"


def test_a_rerun_after_an_unknown_patch_outcome_confirms_admission_before_it_exits_zero(cluster: Cluster) -> None:
    cluster.patch_error, cluster.patch_applies = "error: context deadline exceeded", True
    cluster.record_unreadable_after_patch = True
    code, lines = raise_to(cluster)
    assert code == 2 and "unknown" in lines[0]
    assert not any("Nothing changed" in line for line in lines)
    assert any(f"--probe {OLD}" in line for line in lines), "the rerun needs a removed image, and this run names one"
    # The server applied the patch but still judges by the old record. No workload or database row names a removed
    # image, and an image that no record holds is refused by every record, so the rerun has nothing to prove with.
    cluster.record_unreadable_after_patch = False
    cluster.stale_for = 10**6
    code, lines = raise_to(cluster)
    assert code == 2 and lines[0].startswith("Record raised, enforcement of the removed set unconfirmed")
    assert "--probe IMAGE" in lines[1] and not cluster.created_in, "nothing was probed, so nothing is claimed"
    code, lines = raise_to(cluster, probe=OLD)
    assert code == 2 and lines[0].startswith("Record raised, enforcement unconfirmed")
    cluster.stale_for = 0
    code, lines = raise_to(cluster, probe=OLD)
    assert code == 0 and lines[0].startswith("The floor is 1.3.0")
    assert len(cluster.patches) == 1, "the rerun must not patch again"


def test_the_first_output_line_is_the_outcome(cluster: Cluster, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    cluster.statefulsets = [statefulset("cell-a", MID, annotations={"exomem.io/previous-image": OLD})]
    monkeypatch.setattr(rcf, "subprocess_runner", cluster)
    monkeypatch.setattr(sys, "argv", ["raise_cell_image_floor.py", "1.3.0"])
    assert rcf.main() == 1
    first, *rest = capsys.readouterr().out.splitlines()
    assert first.startswith("Refused") and "references: 1" in first and "Nothing changed" in first
    assert rest[-1].startswith("If this list keeps changing, scale cellctl to 0")
