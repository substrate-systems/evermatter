"""The operator's run of an item removal, step by step on a cluster that lives in memory."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import cloud_item_removal as tool  # noqa: E402

CELL = "aaaaaaaaaaaaaaaa"
NAMESPACE = f"exo-cell-{CELL}"
IMAGE = "registry.example/cell@sha256:" + "a" * 64
POINT = {"kept": "1" * 64, "clean": "2" * 64, "old": "3" * 64}


class Cluster(tool.Cluster):
    """Objects by kind and name. A claim gets a volume at once, and a Job ends at once with what `answers` holds."""

    def __init__(self) -> None:
        super().__init__("kubeconfig")
        self.objects: dict[tuple[str, str], dict] = {}
        self.ran: list[str] = []
        self.failing = ""
        self.put("storageclass", "a-class", {"provisioner": "csi.example"})
        self.put("statefulset", "cell", {"spec": {"replicas": 1}, "status": {"readyReplicas": 1}})
        self.put("networkpolicy", "runtime-ingress", {"spec": {"ingress": [
            {"ports": [{"port": tool.manifests.CELL_PORT}]}, {"ports": [{"port": 8766}]}]}})
        self.put("secret", "cell-credentials", {"data": {}})
        self.bind("cell-data", "volume-old")

    def put(self, kind: str, name: str, body: dict) -> None:
        self.objects[kind, name] = {"metadata": {"name": name}, **body}

    def bind(self, claim: str, volume: str) -> None:
        self.put("pvc", claim, {"status": {"phase": "Bound"}, "spec": {
            "volumeName": volume, "storageClassName": "a-class", "resources": {"requests": {"storage": "5Gi"}}}})
        if ("pv", volume) not in self.objects:
            self.put("pv", volume, {"spec": {"persistentVolumeReclaimPolicy": "Delete",
                                             "csi": {"volumeHandle": f"handle-{volume}"}}})

    def get(self, kind, name, namespace=None):
        found = self.objects.get((kind, name))
        if kind == "pv" and found and found["spec"]["persistentVolumeReclaimPolicy"] == "Delete" and not any(
                each["spec"]["volumeName"] == name for (of, _), each in self.objects.items() if of == "pvc"):
            del self.objects[kind, name]  # the provisioner deletes a volume that nobody holds
            return None
        return copy.deepcopy(found)

    def apply(self, run, document):
        kind, name = document["kind"], document["metadata"]["name"]
        if kind == "PersistentVolumeClaim":
            self.bind(name, document["spec"].get("volumeName") or f"volume-{name}")
        elif kind == "Job":
            phase = document["spec"]["template"]["spec"]["containers"][0]["command"][-1]
            kind_of = name.split("-")[2] if name.startswith("item-removal") else name
            self.ran.append(kind_of)
            failed = kind_of == self.failing or phase == self.failing
            self.put("job", name, {"status": {"failed": 1} if failed else {"succeeded": 1}})

    def delete(self, run, kind, name):
        self.objects.pop((kind, name), None)
        self.get("pv", "volume-old")

    def patch(self, kind, name, patch, *, namespace=None, how="merge"):
        self.objects[kind, name]["spec"].update(patch["spec"])

    def kubectl(self, *args, **more):
        if "scale" in args and "statefulset" in args:
            count = int(args[-1].split("=")[1])
            self.objects["statefulset", "cell"].update(spec={"replicas": count}, status={"readyReplicas": count})
        return ""


@pytest.fixture
def world(tmp_path, monkeypatch):
    cluster, statements = Cluster(), []
    monkeypatch.setattr(tool, "STATE", tmp_path)
    monkeypatch.setattr(tool.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(tool, "until", lambda found, what, seconds, pause=5: found() or pytest.fail(what))

    def sql(statement, **values):
        statements.append((statement.split(" SET ")[1].split(" ")[0], values))
        return "t" if values.get("active") == "true" else "f"

    monkeypatch.setattr(tool, "sql", sql)
    restore = tool.restore
    monkeypatch.setattr(restore, "_read_cell_namespace", lambda *_: (NAMESPACE, {}))
    monkeypatch.setattr(restore, "runtime_of", lambda _set: (IMAGE, {}))
    monkeypatch.setattr(restore, "check_idle", lambda *_: None)
    monkeypatch.setattr(restore, "check_outside_backup_window", lambda *_: None)
    monkeypatch.setattr(restore, "_running_pods", lambda *_a, **_k: [
        "cell-0"] * cluster.objects["statefulset", "cell"]["spec"]["replicas"])
    monkeypatch.setattr(restore, "_cellctl", lambda _config: {"spec": {"replicas": 1, "selector": {"matchLabels": {}}}})
    monkeypatch.setattr(restore, "platform_settings", lambda _deployment: restore.PlatformSettings(
        "bucket", "https://store.example", "cell-bucket", "https://store.example", ()))
    points = iter((POINT["kept"], POINT["clean"]))
    monkeypatch.setattr(tool, "said", lambda _c, _r, name: next(points) if name.startswith("cell-backup") else "{}")
    monkeypatch.setattr(tool, "last_line", lambda _c, _r, name: json.dumps(
        {"older": [POINT["old"], POINT["kept"]]} if "older" in name else {}))
    run = tool.begin(cluster, CELL)
    run.done = "planned"
    return cluster, run, statements


def go(cluster, run, *names):
    for name in names:
        tool.take(cluster, run, name, **({"request": "{}"} if name in tool.WITH_REQUEST else {}))


TO_VERIFIED = ("stop", "keep", "apply", "clean-backup", "swap", "start", "verify")


def routed(cluster) -> bool:
    return any(port["port"] == tool.manifests.CELL_PORT
               for rule in cluster.objects["networkpolicy", "runtime-ingress"]["spec"]["ingress"] for port in rule["ports"])


def left(cluster, kind) -> set[str]:
    return {name for of, name in list(cluster.objects) if of == kind and cluster.get(of, name)}


def test_a_whole_run_leaves_the_cell_on_the_clean_volume_alone(world):
    """Defect: a volume, claim or Job with a word of the item outlives the run."""
    cluster, run, statements = world
    go(cluster, run, *TO_VERIFIED)
    assert not routed(cluster), "nobody can save before the second proof"
    assert {"volume-old", run.new_volume} <= left(cluster, "pv"), "the way back is there until the routes open"
    go(cluster, run, "open")
    assert routed(cluster) and cluster.get("pvc", "cell-data")["spec"]["volumeName"] == run.new_volume
    pointer, flag = [each for each in statements if each[0] != "volume_id"][-2:]
    assert pointer == ("last_backup_snapshot", {"cell": CELL, "point": POINT["clean"]}) and flag[1]["active"] == "false"
    go(cluster, run, "check-backup", "list-points", "retire-points", "destroy")
    assert left(cluster, "pv") == {run.new_volume} and left(cluster, "pvc") == {"cell-data"}
    assert not left(cluster, "job") and run.older == [POINT["old"], POINT["kept"]]
    assert cluster.ran == ["cell-backup", "apply", "cell-backup", "verify", "cell-restore", "restored", "older", "prune"]


@pytest.mark.parametrize("steps", range(1, len(TO_VERIFIED) + 1))
def test_every_step_before_the_opening_has_a_way_back(world, steps):
    """Defect: a run that stopped leaves the cell on a half-made volume, or a copy of the account behind."""
    cluster, run, statements = world
    go(cluster, run, *TO_VERIFIED[:steps], "back")
    assert cluster.get("pvc", "cell-data")["spec"]["volumeName"] == "volume-old" and routed(cluster)
    assert left(cluster, "pv") == {"volume-old"} and left(cluster, "pvc") == {"cell-data"}
    assert cluster.objects["pv", "volume-old"]["spec"]["persistentVolumeReclaimPolicy"] == "Delete", "as it was"
    assert cluster.objects["statefulset", "cell"]["spec"]["replicas"] == 1
    assert statements[-1] == ("removal_active", {"cell": CELL, "active": "false"})
    assert all(values.get("point") != POINT["clean"] for _name, values in statements)


@pytest.mark.parametrize("phase", ["apply", "verify"])
def test_a_proof_that_fails_stops_the_run_and_the_way_back_is_open(world, phase):
    cluster, run, _statements = world
    cluster.failing = phase
    with pytest.raises(tool.Stop):
        go(cluster, run, *TO_VERIFIED)
    assert "volume-old" in left(cluster, "pv") and not left(cluster, "job")
    with pytest.raises(tool.Stop):
        go(cluster, run, "open")
    go(cluster, tool.load(run.run), "back")
    assert left(cluster, "pv") == {"volume-old"}


def test_there_is_no_way_back_once_the_routes_are_open(world):
    """Defect: going back loses what the owner saved on the new volume."""
    cluster, run, _statements = world
    go(cluster, run, *TO_VERIFIED, "open")
    with pytest.raises(tool.Stop):
        go(cluster, run, "back")


def test_the_old_volume_stays_while_the_cell_still_serves_from_it(world):
    cluster, run, _statements = world
    run.done, run.new_volume = "retired", "volume-other"
    with pytest.raises(tool.Stop):
        go(cluster, run, "destroy")
    assert "volume-old" in left(cluster, "pv")


def test_a_cell_on_a_nodes_own_disk_is_refused_unless_it_is_disposable(world, monkeypatch):
    """Defect: the remains of the item on a node's disk stay readable with the key of every other cell there."""
    cluster, _run, _statements = world
    cluster.objects["storageclass", "a-class"]["provisioner"] = tool.LOCAL_PROVISIONER
    with pytest.raises(tool.Stop):
        tool.begin(cluster, CELL)
    monkeypatch.setattr(tool.restore, "_read_cell_namespace",
                        lambda *_: (NAMESPACE, {"annotations": {tool.DISPOSABLE: "true"}}))
    assert tool.begin(cluster, CELL).done == "new"
