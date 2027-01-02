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
        self.failing = self.bindings = ""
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
        if "rolebindings" in args:
            return self.bindings
        if args[:2] == ("get", "pv"):
            return json.dumps({"items": [
                {"metadata": each["metadata"], "spec": {
                    **each["spec"], "storageClassName": "a-class", "capacity": {"storage": "5Gi"}, "claimRef": {
                        "namespace": NAMESPACE, "name": next((claim for (of, claim), held in self.objects.items()
                                                              if of == "pvc" and held["spec"]["volumeName"] == name), "")}}}
                for (kind, name), each in self.objects.items() if kind == "pv"]})
        if args[:2] == ("get", "storageclass"):
            return json.dumps({"items": [each for (kind, _), each in self.objects.items() if kind == "storageclass"]})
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
        if "custody_observation" in statement:
            return json.dumps({"account": "t", "custody": {
                "volume": "per-cell-key", "node_swap": "inactive", "node_core_policy": "controlled"}})
        if statement.startswith("SELECT"):
            return ""
        statements.append(("case" if "removal_cases" in statement else statement.split(" SET ")[1].split(" ")[0], values))
        return values.get("state") or ("t" if values.get("active") == "true" else "f")

    def export(_recipient, out):
        out.write_text(json.dumps(statements))

    monkeypatch.setattr(tool.cases, "sql", sql)
    monkeypatch.setattr(tool.cases, "export", export)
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
    # The backup Job's termination message: the id with the volume's use, and further lines.
    points = iter(f"{POINT[which]} 1048576 8388608\n0 0 1790000000" for which in ("kept", "clean"))
    monkeypatch.setattr(tool, "said", lambda _c, _r, name: next(points) if name.startswith("cell-backup") else "{}")
    monkeypatch.setattr(tool, "last_line", lambda _c, _r, name: json.dumps(
        {"older": [POINT["old"], POINT["kept"]]} if "older" in name else {}))
    return cluster, planned(cluster), statements


PLAN = {"note": "evermatter://memory/note", "recipient": "age1", "window": "08:00 to 12:00",
        "start": tool.dt.date(2027, 2, 1), "speeds": (600, 60, 10), "retired": [], "free_bytes": None}
ITEM = "6f1c1d5e-0000-4000-8000-000000000001"


def planned(cluster, earlier=None, **changes):
    """A run whose plan is there, as `plan` leaves it after it has fetched both parts."""
    run = tool.begin(cluster, CELL)
    tool.ask(cluster, run, earlier, **PLAN)
    (run.folder / "operator.json").write_text(json.dumps({
        "item": f"evermatter://memory/{ITEM}", "binding": "4" * 64, "digest": "5" * 64, "open": 0,
        "lines": [{"id": "a", "covers": ["a"]}],
        "goes": [{"id": "g"}], "wait_again": earlier is None, "blocks": {}, **changes}))
    run.done = "planned"
    return run


APPROVE = {"digest": "5" * 64, "at": "2026-12-02T00:00:00Z", "asked_at": "2026-12-01T00:00:00Z",
           "requester": "6f1c1d5e-0000-4000-8000-000000000002", "second_factor": False}
NOTHING = json.dumps({"Prefix": f"cells/{CELL}/"})
EMPTY = {"versions": NOTHING, "uploads": NOTHING, "media_versions": NOTHING, "media_uploads": NOTHING}


def go(cluster, run, *names):
    given = {"approve": APPROVE, "accept": {"recipient": "age1"}, "close": EMPTY}
    for name in names:
        tool.take(cluster, run, name, **given.get(name, {}))
        if run.exported != run.read_back:
            stored = tool.STATE / "store.age"
            stored.write_bytes((run.folder / "cases.age").read_bytes())
            tool.read_back(run, stored)


def states(statements) -> list[str]:
    return [values["state"] for name, values in statements if name == "case" and "state" in values]


TO_VERIFIED = ("approve", "accept", "stop", "keep", "apply", "clean-backup", "swap", "start", "verify")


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
    names = [name for name, _values in statements]
    assert names[-4:] == ["case", "last_backup_snapshot", "removal_active", "case"], "the case comes before the routes"
    assert statements[-3][1]["point"] == POINT["clean"] and statements[-2][1]["active"] == "false"
    go(cluster, run, "check-backup", "list-points", "retire-points", "destroy")
    assert cluster.objects["pv", run.new_volume]["spec"]["persistentVolumeReclaimPolicy"] == "Delete", "as its class says"
    assert left(cluster, "pv") == {run.new_volume} and left(cluster, "pvc") == {"cell-data"}
    assert not left(cluster, "job") and run.older == [POINT["old"], POINT["kept"]]
    go(cluster, run, "close")
    assert states(statements) == ["retiring", "retiring", "live_removed", "closed"] and run.done == "closed"
    expected = ["cell-backup", "apply", "cell-backup", "verify", "cell-restore", "restored", "older", "prune"]
    assert len(cluster.ran) == len(expected)
    assert all(name.startswith(start) for name, start in zip(cluster.ran, expected, strict=True))


@pytest.mark.parametrize("steps", range(3, len(TO_VERIFIED) + 1))
def test_every_step_before_the_opening_has_a_way_back(world, steps):
    """Defect: a run that stopped leaves the cell on a half-made volume, or a copy of the account behind."""
    cluster, run, statements = world
    go(cluster, run, *TO_VERIFIED[:steps], "back")
    assert cluster.get("pvc", "cell-data")["spec"]["volumeName"] == "volume-old" and routed(cluster)
    assert left(cluster, "pv") == {"volume-old"} and left(cluster, "pvc") == {"cell-data"}
    assert cluster.objects["pv", "volume-old"]["spec"]["persistentVolumeReclaimPolicy"] == "Delete", "as it was"
    assert cluster.objects["statefulset", "cell"]["spec"]["replicas"] == 1
    assert states(statements) == ["rolled_back"]
    assert [values["active"] for name, values in statements if name == "removal_active"] == ["true", "false"]
    points = [values["point"] for name, values in statements if name == "last_backup_snapshot"]
    assert points == ([POINT["kept"]] if "apply" in TO_VERIFIED[:steps] else []), "never the backup without the item"


def test_the_way_back_takes_the_pointer_to_the_clean_backup_back(world, monkeypatch):
    """Defect: `open` stops after it named the clean backup, the cell goes back, and its next recovery lacks the item."""
    cluster, run, statements = world
    go(cluster, run, *TO_VERIFIED)
    patch = cluster.patch

    def failing(kind, name, change, **more):
        if (kind, name) == ("pv", run.new_volume):
            raise tool.Stop("no answer")
        patch(kind, name, change, **more)

    with monkeypatch.context() as broken:
        broken.setattr(cluster, "patch", failing)
        with pytest.raises(tool.Stop):
            go(cluster, run, "open")
    assert run.done == "verified" and not routed(cluster)
    go(cluster, run, "back")
    assert [values["point"] for name, values in statements if name == "last_backup_snapshot"] == [POINT["clean"], POINT["kept"]]
    assert left(cluster, "pv") == {"volume-old"} and states(statements)[-1] == "rolled_back"


@pytest.mark.parametrize("fails", [False, True])
def test_an_opening_ends_with_its_fetch(world, monkeypatch, tmp_path, fails):
    """Defect: the way into the cell stays open until its time limit, or the next step deletes its own Job with it."""
    _cluster, run, _statements = world
    folder, ended = tmp_path / "opened", []

    def command(words, **_more):
        if words[0] == "kubectl":
            return tool.subprocess.CompletedProcess(words, int(fails), b"a part", b"")
        if words[2] == "mint":
            folder.mkdir()
            (folder / "kubeconfig").write_text("x")
            (folder / "opening").write_text("opening=abc\n")
            return tool.subprocess.CompletedProcess(words, 0, f"{folder}\n", "")
        ended.append(words[-2:])
        return tool.subprocess.CompletedProcess(words, 0)

    monkeypatch.setattr(tool.subprocess, "run", command)
    try:
        with tool.opening(run) as execute:
            assert not ended and execute("a-pod", "cat", "owner.age") == b"a part"
    except tool.Stop:
        assert fails
    assert ended == [[NAMESPACE, "break-glass-abc"]] and not folder.exists()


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


def test_nothing_starts_before_the_store_has_shown_the_case(world, tmp_path):
    """Defect: a recovery of the control database forgets the case, and an older backup brings the item back."""
    cluster, run, _statements = world
    tool.take(cluster, run, "approve", **APPROVE)
    tool.take(cluster, run, "accept", recipient="age1")
    with pytest.raises(tool.Stop):
        tool.take(cluster, run, "stop")
    with pytest.raises(tool.Stop):
        tool.read_back(run, run.folder / "cases.age")
    other = tmp_path / "other.age"
    other.write_text("an older export")
    with pytest.raises(tool.Stop):
        tool.read_back(run, other)
    assert cluster.objects["statefulset", "cell"]["spec"]["replicas"] == 1


def test_a_run_waits_for_the_end_of_the_wait(world):
    cluster, run, statements = world
    with pytest.raises(ValueError, match="another digest"):
        tool.take(cluster, run, "approve", **{**APPROVE, "digest": "6" * 64})
    yesterday = (tool.dt.datetime.now(tool.dt.UTC) - tool.dt.timedelta(hours=25)).isoformat()
    tool.take(cluster, run, "approve", **{**APPROVE, "at": yesterday})
    with pytest.raises(tool.Stop):
        tool.take(cluster, run, "accept", recipient="age1")
    assert not statements and run.done == "approved"


def test_the_cell_does_not_stop_while_an_opening_is_left(world):
    """Defect: the end of the opening deletes the Job that writes the clean copy."""
    cluster, run, _statements = world
    go(cluster, run, "approve", "accept")
    cluster.bindings = "rolebinding.rbac.authorization.k8s.io/break-glass-abc\n"
    with pytest.raises(tool.Stop):
        go(cluster, run, "stop")
    assert cluster.objects["statefulset", "cell"]["spec"]["replicas"] == 1


def test_a_second_factor_shortens_the_wait(world):
    cluster, run, _statements = world
    yesterday = (tool.dt.datetime.now(tool.dt.UTC) - tool.dt.timedelta(hours=25)).isoformat()
    tool.take(cluster, run, "approve", **{**APPROVE, "at": yesterday, "second_factor": True})
    tool.take(cluster, run, "accept", recipient="age1")
    assert run.done == "accepted"


@pytest.mark.parametrize("more_goes", [False, True])
def test_the_wait_goes_on_over_a_new_plan_only_when_nothing_more_goes(world, more_goes):
    """Defect: a worthless note is approved, and after its wait the words of other pages are put into the plan."""
    cluster, run, _statements = world
    tool.take(cluster, run, "approve", **APPROVE)
    later = planned(cluster, run, wait_again=more_goes, goes=[{"id": "g"}, {"id": "h"}] if more_goes else [])
    request = tool.part_of(later, "request.json")
    assert request["case"] == tool.part_of(run, "request.json")["case"] and request["approved_goes"] == ["g"]
    at = "2026-12-31T00:00:00+00:00"
    tool.take(cluster, later, "approve", **{**APPROVE, "at": at})
    assert later.wait_from == (at if more_goes else "2026-12-02T00:00:00+00:00")
    assert later.approved_goes == (["g", "h"] if more_goes else ["g"])


def test_a_dropped_plan_leaves_nothing(world):
    cluster, run, _statements = world
    (run.folder / "owner.age").write_text("x")
    tool.take(cluster, run, "drop")
    assert [each.name for each in run.folder.iterdir()] == ["run.json"]


def test_every_disk_of_the_cell_is_on_the_list():
    """Defect: a disk that an earlier move left behind still holds the item, and nobody hears of it."""
    def disk(name, namespace=NAMESPACE, claim="cell-data", of="own", handle=""):
        return {"metadata": {"name": name}, "spec": {
            "storageClassName": of, "capacity": {"storage": "5Gi"}, "claimRef": {"namespace": namespace, "name": claim},
            "csi": {"volumeHandle": handle or name}}}

    found = tool.requests.volumes(
        [disk("serving"), disk("left"), disk("other-cell", "exo-cell-b"), disk("mine", claim="scratch"), disk("node", of="disk"),
         disk("known", handle="h1")],
        namespace=NAMESPACE, serving="serving", own_claims=["scratch"], local_classes=["disk"],
        custody={"volume": "per-cell-key", "retained_volumes": [{"volume_id": "h1"}, {"volume_id": "h2"}, {"volume_id": None}]})
    assert [(each["name"], each["serving"], each["key"], each["local"]) for each in found] == [
        ("known", False, "per-cell-key", False), ("left", False, "per-cell-key", False), ("node", False, "unknown", True),
        ("serving", True, "per-cell-key", False), ("h2", False, "unknown", False),
        ("a volume without a name", False, "unknown", False)]
    assert {each["bytes"] for each in found} == {5 * 2**30, 0}


def test_a_step_that_stopped_while_the_routes_opened_goes_on_and_not_back(world, monkeypatch):
    cluster, run, _statements = world
    go(cluster, run, *TO_VERIFIED)
    with monkeypatch.context() as broken:
        broken.setattr(tool, "hold", lambda *_: (_ for _ in ()).throw(tool.Stop("no database")))
        with pytest.raises(tool.Stop):
            go(cluster, run, "open")
    assert run.done == "opening"
    with pytest.raises(tool.Stop):
        go(cluster, run, "back")
    stored = tool.STATE / "store.age"
    stored.write_bytes((run.folder / "cases.age").read_bytes())
    tool.read_back(run, stored)
    go(cluster, run, "open")
    assert run.done == "open" and routed(cluster)


@pytest.mark.parametrize("store", ["versions", "media_versions"])
def test_a_case_stays_open_while_an_older_copy_or_a_copy_of_the_run_is_left(world, store):
    """Defect: the case closes while the backups or the media files still have a version of the item."""
    cluster, run, statements = world
    go(cluster, run, *TO_VERIFIED, "open", "check-backup", "list-points", "retire-points", "destroy")
    assert not any((run.folder / part).exists() for part in tool.PARTS)
    (run.folder / "owner.age").write_text("x")
    with pytest.raises(tool.Stop):
        go(cluster, run, "close")
    (run.folder / "owner.age").unlink()
    with pytest.raises(tool.cases.Refused):
        tool.take(cluster, run, "close", **{**EMPTY, store: json.dumps({"Prefix": "cells/bbbbbbbbbbbbbbbb/"})})
    old = {"Key": f"cells/{CELL}/pack", "LastModified": "2027-01-01T00:00:00Z", "IsLatest": False}
    marker = {"Key": f"cells/{CELL}/pack", "LastModified": "2027-01-03T00:00:00Z", "IsLatest": True}
    listing = json.dumps({**json.loads(NOTHING), "Versions": [old], "DeleteMarkers": [marker]})
    tool.take(cluster, run, "close", **{**EMPTY, store: listing})
    assert run.done == "waiting" and states(statements)[-1] == "awaiting_expiry"
    assert statements[-1][1]["expires_on"] == "2027-02-06"
