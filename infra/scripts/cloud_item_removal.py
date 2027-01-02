#!/usr/bin/env python3
"""Remove one saved item from a Cloud cell for good. Run on the K3s server, as root, from a checkout of the reviewed
release. docs/runbooks/cloud-item-removal.md says when to run each step and what to agree with the account holder first.

Each command is one step of a run. A run keeps its state in a private folder, and a step starts only after the step before
it has finished. No step prints a word of the account.

    plan CELL_ID --note REF --recipient AGE --start DAY --window TEXT --speeds S,S,S [--after RUN_ID]
                                      list what goes, and fetch both parts of the plan
    approve RUN_ID --digest SHA --at TIME --asked-at TIME --requester ID [--second-factor]
                                      record the approval of the account holder; the wait starts
    accept RUN_ID --recipient AGE     after the wait: write the case
    read-back RUN_ID --file FILE      prove that the operator's store holds the cases as they are now
    stop RUN_ID                       stop the cell; from here on its volume is the way back
    keep RUN_ID                       take a stopped backup, for the case that the disk is lost
    apply RUN_ID                      write the clean copy to a new volume and prove it
    clean-backup RUN_ID               back up the clean copy
    swap RUN_ID                       give the cell the new volume
    start RUN_ID                      start the cell with its routes closed
    verify RUN_ID                     prove what the cell built on the copy
    open RUN_ID                       open the routes; there is no way back after this step
    check-backup RUN_ID               restore the clean backup and compare it with the copy
    list-points RUN_ID                list the older restore points of the cell
    retire-points RUN_ID              remove exactly those
    destroy RUN_ID                    destroy the old volume and every other volume of the run
    close RUN_ID --versions FILE --uploads FILE --media-versions FILE --media-uploads FILE
                                      say what is left of the older backups and files and by when it ends; close when
                                      nothing is
    back RUN_ID                       before `open`: start the cell on its old volume again
    status RUN_ID                     say how far the run is and which copies it still has

Each step that changes the case writes the exported cases to `cases.age` in the folder of the run. Copy that file to the
operator's store outside the cluster and give what the store then holds to `read-back`. No step but `back` starts before
that, because a recovery of the control database would otherwise forget the removal.

The control database is reached through the environment that psql reads (PGHOST, PGUSER and so on), as its owner.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "cellctl/src"), str(HERE.parent / "key-custodian/src")]

import cloud_removal_cases as cases  # noqa: E402 -- the path above makes it importable
import cloud_removal_request as requests  # noqa: E402
import cloud_restore_manifests as restore  # noqa: E402
from cellctl import item_removal, manifests  # noqa: E402
from cellctl.manifests import CellManifestSpec  # noqa: E402

STATE = Path("/var/lib/evermatter-item-removal")
FIELD_MANAGER = "cloud-item-removal"
RUN_ID = re.compile(r"[0-9a-f]{8}")
CELL_CLAIM = "cell-data"
#: The files of a plan in the folder of its run. The first is encrypted to the account holder.
PARTS = ("owner.age", "operator.json", "request.json")
RESTORED = "restored"  # the claim that the clean backup is restored to, for one comparison
#: A cell on a node's own disk has no volume key of its own, so its remains cannot be made unreadable. Only a cell that an
#: operator made to be thrown away may run here.
DISPOSABLE = "exomem.io/disposable-cell"
LOCAL_PROVISIONER = "topolvm.io"


class Stop(Exception):
    """The step ends here. The message names no word of the account."""


@dataclass
class Run:
    """What a run has done. It holds names of cluster objects and restore points, and nothing of the account."""

    run: str
    cell: str
    namespace: str
    image: str
    storage_class: str
    storage_gib: int
    placement: dict
    stored_key_id: str
    done: str = "new"
    old_volume: str = ""
    new_volume: str = ""
    volume_policy: str = ""
    ingress: list = field(default_factory=list)
    kept_point: str = ""
    clean_point: str = ""
    older: list[str] = field(default_factory=list)
    asked_at: str = ""
    approved_at: str = ""
    requester: str = ""
    wait_from: str = ""
    wait_ends: str = ""
    approved_goes: list[str] = field(default_factory=list)  # what goes in the plan from whose approval the wait runs
    case: str = ""
    recipient: str = ""
    clean_at: str = ""
    exported: str = ""  # the digest of the exported cases that the operator's store must hold
    read_back: str = ""

    @property
    def folder(self) -> Path:
        return STATE / self.run

    def save(self) -> None:
        part = self.folder / "run.json.part"
        part.write_text(json.dumps(asdict(self), indent=1), encoding="ascii")
        part.replace(self.folder / "run.json")

    def spec(self, **more: object) -> CellManifestSpec:
        spec = CellManifestSpec(
            cell_id=self.cell, image=self.image, replicas=0, read_only=False, storage_gib=self.storage_gib,
            storage_class=self.storage_class, placement=self.placement, b2_key_id=self.stored_key_id,
            enforce_pod_templates=True)
        return replace(spec, **more)


def load(run: str) -> Run:
    if not RUN_ID.fullmatch(run):
        raise Stop("not a run ID")
    return Run(**json.loads((STATE / run / "run.json").read_text(encoding="ascii")))


class Cluster:
    """The calls of a step. Every write and every read runs as the node's admin; only the fetch of a plan uses an
    opening, because exec is open to no one else."""

    def __init__(self, kubeconfig: str) -> None:
        self.kubeconfig = kubeconfig

    def kubectl(self, *args: str, **more: object) -> str:
        return restore._kubectl(self.kubeconfig, *args, **more)

    def apply(self, run: Run, document: dict) -> None:
        document["metadata"]["namespace"] = run.namespace
        self.kubectl("apply", "--server-side", "--force-conflicts", f"--field-manager={FIELD_MANAGER}", "-f", "-",
                     payload=json.dumps(document), quiet=document["kind"] == "Secret")

    def get(self, kind: str, name: str, namespace: str | None = None) -> dict | None:
        out = self.kubectl(*(["-n", namespace] if namespace else []), "get", kind, name, "--ignore-not-found", "-o", "json")
        return json.loads(out) if out.strip() else None

    def delete(self, run: Run, kind: str, name: str) -> None:
        self.kubectl("-n", run.namespace, "delete", kind, name, "--ignore-not-found", "--wait=true", "--timeout=300s",
                     *(["--cascade=foreground"] if kind == "job" else []))

    def patch(self, kind: str, name: str, patch: object, *, namespace: str | None = None, how: str = "merge") -> None:
        self.kubectl(*(["-n", namespace] if namespace else []), "patch", kind, name, f"--type={how}", "--patch",
                     json.dumps(patch))


def until(found: Callable[[], bool], what: str, seconds: int, pause: float = 5) -> None:
    end = time.monotonic() + seconds
    while not found():
        if time.monotonic() > end:
            raise Stop(f"{what} did not happen in {seconds} s")
        time.sleep(pause)


# --- the case --------------------------------------------------------------


#: The columns that a step may set, with their types. The names below are fixed text, and every value is a variable.
_COLUMNS = {"rolled_back_at": "timestamptz", "live_removed_at": "timestamptz", "expires_on": "date",
            "expiry_missed_on": "date", "closed_at": "timestamptz", "clean_snapshot_id": "text",
            "clean_snapshot_at": "timestamptz"}
_CASE = {"case_id": "uuid", "tenant_id": "uuid", "requester_id": "uuid", "item_id": "uuid", "requested_at": "timestamptz",
         "approved_at": "timestamptz"}


def now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def export(run: Run) -> None:
    out = run.folder / "cases.age"
    cases.export(run.recipient, out)
    run.exported = hashlib.sha256(out.read_bytes()).hexdigest()
    print(f"copy {out} to the operator's store, and give what the store holds to read-back")


def mark(run: Run, state: str, **values: str) -> None:
    """Write how far the case is, and export it. The row refuses a state that lacks its times."""
    sets = "".join(f", {name} = (:'{name}')::{_COLUMNS[name]}" for name in values)
    if state == "closed":
        sets += ", request_digest = NULL, expires_on = COALESCE(expires_on, current_date)"
    done = cases.sql(f"UPDATE exomem_cloud_removal_cases SET state = :'state'{sets} WHERE case_id = (:'case')::uuid "
                     "AND state NOT IN ('rolled_back', 'undone', 'closed') RETURNING state;",
                     state=state, case=run.case, **values)
    if done.splitlines()[:1] != [state]:
        raise Stop("the case did not take its new state")
    export(run)


def part_of(run: Run, name: str) -> dict:
    return json.loads((run.folder / name).read_text(encoding="utf-8"))


def approve(_cluster: Cluster, run: Run, digest: str, at: str, asked_at: str, requester: str, second_factor: bool) -> None:
    """The approval came by a mail whose sender is proven, as the runbook says. Nothing of the cell changes."""
    when = cases.moment(at)
    if not cases.moment(asked_at) <= when <= dt.datetime.now(dt.UTC):
        raise Stop("the approval is older than the request, or lies ahead")
    running = (run.wait_from, run.approved_goes) if run.wait_from else None
    run.wait_from, run.approved_goes, run.wait_ends = requests.approve(
        part_of(run, "operator.json"), digest=digest, at=when, second_factor=second_factor, running=running)
    run.asked_at, run.approved_at, run.requester = asked_at, at, str(uuid.UUID(requester))
    print(f"the wait ends at {run.wait_ends}; tell the account's address what was approved")


def accept(_cluster: Cluster, run: Run, recipient: str) -> None:
    """The wait is over. The case is there before anything of the cell changes."""
    if cases.moment(run.wait_ends) > dt.datetime.now(dt.UTC):
        raise Stop(f"the wait of this case ends at {run.wait_ends}")
    request, part = part_of(run, "request.json"), part_of(run, "operator.json")
    values = {
        "case_id": request["case"], "tenant_id": request["account"], "requester_id": run.requester,
        "item_id": part["item"].rsplit("/", 1)[-1], "requested_at": run.asked_at, "approved_at": run.approved_at}
    columns = ", ".join(_CASE)
    typed = ", ".join(f"(:'{name}')::{kind}" for name, kind in _CASE.items())
    cases.sql(f"INSERT INTO exomem_cloud_removal_cases (cell_id, reason_code, state, accepted_at, request_digest, {columns}) "
              f"VALUES (:'cell', 'owner_request', 'accepted', now(), decode(:'digest', 'hex'), {typed}) "
              "ON CONFLICT (case_id) DO NOTHING;", cell=run.cell, digest=part["binding"], **values)
    run.case, run.recipient = request["case"], recipient
    export(run)


def read_back(run: Run, file: Path) -> None:
    if hashlib.sha256(file.read_bytes()).hexdigest() != run.exported:
        raise Stop("the store holds another file than the last export")
    if file.resolve().is_relative_to(run.folder.resolve()):
        raise Stop("read the file back from the store, not from the folder of the run")
    run.read_back = run.exported
    run.save()


# --- volumes ---------------------------------------------------------------


def volume_of(cluster: Cluster, run: Run, claim: str) -> str:
    found = cluster.get("pvc", claim, run.namespace)
    return (found or {}).get("spec", {}).get("volumeName", "")


def make_claim(cluster: Cluster, run: Run, what: str) -> str:
    """An empty claim of this run. cellctl can put its smaller quota back between the two calls, so try again."""
    document = item_removal.render_claim(run.spec(), what, run.run)
    for attempt in range(5):
        cluster.apply(run, item_removal.render_quota(run.spec()))
        try:
            cluster.apply(run, document)
            return document["metadata"]["name"]
        except RuntimeError:
            if attempt == 4:
                raise
            time.sleep(2)
    raise AssertionError


def destroy_volume(cluster: Cluster, volume: str) -> None:
    """Let the provisioner delete a volume that no claim holds, and wait until it has."""
    if not volume or cluster.get("pv", volume) is None:
        return
    cluster.patch("pv", volume, {"spec": {"persistentVolumeReclaimPolicy": "Delete"}})
    until(lambda: cluster.get("pv", volume) is None, "the deletion of a volume", 600)


def destroy_claim(cluster: Cluster, run: Run, claim: str) -> None:
    volume = volume_of(cluster, run, claim)
    if volume:
        cluster.patch("pv", volume, {"spec": {"persistentVolumeReclaimPolicy": "Delete"}})
    cluster.delete(run, "pvc", claim)
    destroy_volume(cluster, volume)


def serve_from(cluster: Cluster, run: Run, volume: str, other: str) -> None:
    """Give the stopped cell the claim of its usual name on `volume`. Both volumes stay, whatever fails in between, and
    the step can run again."""
    for each in (volume, other):
        cluster.patch("pv", each, {"spec": {"persistentVolumeReclaimPolicy": "Retain"}})
    if volume_of(cluster, run, CELL_CLAIM) != volume:
        for claim in (CELL_CLAIM, item_removal.name_of("clean", run.run)):
            cluster.delete(run, "pvc", claim)
        # The claim is named in the volume first, so that no other claim can take it.
        cluster.patch("pv", volume, {"spec": {"claimRef": None}})
        cluster.patch("pv", volume, {"spec": {"claimRef": {
            "apiVersion": "v1", "kind": "PersistentVolumeClaim", "namespace": run.namespace, "name": CELL_CLAIM}}})
        claim = manifests.render_pvc(run.spec())
        claim["spec"]["volumeName"] = volume
        cluster.apply(run, claim)
    until(lambda: (cluster.get("pvc", CELL_CLAIM, run.namespace) or {}).get("status", {}).get("phase") == "Bound",
          "the cell's claim on the volume", 300)
    # cellctl records the volume that it finds under a row without one.
    gone = handle_of(cluster, other)
    cases.sql("UPDATE exomem_cloud_cells SET volume_id = NULL WHERE cell_id = :'cell' AND volume_id = :'gone';",
        cell=run.cell, gone=gone)


def handle_of(cluster: Cluster, volume: str) -> str:
    return cluster.get("pv", volume)["spec"]["csi"]["volumeHandle"]


# --- jobs ------------------------------------------------------------------


def job_state(cluster: Cluster, run: Run, name: str) -> str:
    status = (cluster.get("job", name, run.namespace) or {}).get("status", {})
    return "done" if status.get("succeeded") else "failed" if status.get("failed") else "running"


def pods_named(cluster: Cluster, run: Run, name: str) -> list[dict]:
    found = cluster.kubectl("-n", run.namespace, "get", "pods", "-l", f"job-name={name}", "-o", "json")
    return json.loads(found)["items"]


def last_line(cluster: Cluster, run: Run, name: str) -> str:
    """What a phase said: one line of codes, counts and ids. A termination message is too short for a long list."""
    return (cluster.kubectl("-n", run.namespace, "logs", f"job/{name}").strip().splitlines() or [""])[-1]


def said(cluster: Cluster, run: Run, name: str) -> str:
    """The termination message of a Job's pod."""
    for pod in pods_named(cluster, run, name):
        for status in pod.get("status", {}).get("containerStatuses", []):
            if message := status.get("state", {}).get("terminated", {}).get("message"):
                return message.strip()
    return ""


@contextlib.contextmanager
def job(cluster: Cluster, run: Run, document: dict, files: dict[str, str] | None = None) -> Iterator[str]:
    """Run a Job, and remove it and its Secret also when the step stops."""
    name = document["metadata"]["name"]
    request = item_removal.name_of("request", run.run)
    try:
        if files is not None:
            cluster.apply(run, item_removal.render_request(run.spec(), run.run, files))
        cluster.apply(run, document)
        yield name
    finally:
        cluster.delete(run, "job", name)
        if files is not None:
            cluster.delete(run, "secret", request)


def finish(cluster: Cluster, run: Run, name: str, seconds: int) -> str:
    until(lambda: job_state(cluster, run, name) != "running", f"the end of {name}", seconds)
    message = said(cluster, run, name)
    if job_state(cluster, run, name) == "failed":
        raise Stop(f"{name} stopped: {message[:2000] or 'it gave no reason'}")
    return message


def phase(cluster: Cluster, run: Run, name: str, *, claim: str = "", files: dict[str, str] | None = None) -> dict:
    settings = restore.platform_settings(restore._cellctl(cluster.kubeconfig))
    document = item_removal.render_job(
        run.spec(), name, run.run, data_claim=claim,
        **manifests.backup_job_store(settings, stored_key=bool(run.stored_key_id)))
    with job(cluster, run, document, files if files is not None else {}) as running:
        finish(cluster, run, running, document["spec"]["activeDeadlineSeconds"] + 60)
        return json.loads(last_line(cluster, run, running))


def back_up(cluster: Cluster, run: Run, claim: str) -> str:
    """A backup of a volume that nothing writes, without retention. Gives the id of the restore point."""
    settings = restore.platform_settings(restore._cellctl(cluster.kubeconfig))
    now = dt.datetime.now(dt.UTC)
    document = manifests.render_backup_job(
        run.spec(hold_kind="backup", hold_started_at=now.isoformat()), claim_name=claim, retention="none",
        **manifests.backup_job_store(settings, stored_key=bool(run.stored_key_id)))
    with job(cluster, run, document) as running:
        report = finish(cluster, run, running, 960)
    # The backup Job reports the id first on its first line; its use of the volume and later lines follow it.
    point = report.partition("\n")[0].partition(" ")[0]
    if not manifests.SNAPSHOT_ID_RE.fullmatch(point):
        raise Stop("the backup named no restore point")
    return point


# --- the cell --------------------------------------------------------------


def scale(cluster: Cluster, run: Run, replicas: int) -> None:
    cluster.kubectl("-n", run.namespace, "scale", "statefulset", "cell", f"--replicas={replicas}")


def pods_of(cluster: Cluster, run: Run) -> list:
    return restore._running_pods(cluster.kubeconfig, run.namespace,
                                 statefulset=cluster.get("statefulset", "cell", run.namespace))


def wait_ready(cluster: Cluster, run: Run, seconds: int) -> None:
    until(lambda: (cluster.get("statefulset", "cell", run.namespace) or {}).get("status", {}).get("readyReplicas") == 1,
          "the start of the cell", seconds)


def hold(run: Run, active: bool) -> None:
    """While the flag is set, cellctl leaves the cell alone."""
    changed = cases.sql("UPDATE exomem_cloud_cells SET removal_active = (:'active')::boolean WHERE cell_id = :'cell' "
                  "RETURNING removal_active;", cell=run.cell, active=str(active).lower())
    if changed.splitlines()[:1] != ["t" if active else "f"]:
        raise Stop("the row of the cell did not take the flag")


def close_routes(cluster: Cluster, run: Run) -> None:
    """Take the gateway's way to the cell away, and keep the one of cellctl's health check."""
    policy = cluster.get("networkpolicy", "runtime-ingress", run.namespace)
    found = policy["spec"]["ingress"]
    closed = [rule for rule in found if all(port["port"] != manifests.CELL_PORT for port in rule["ports"])]
    if len(closed) != len(found):
        run.ingress = found
        run.save()
        cluster.patch("networkpolicy", "runtime-ingress", {"spec": {"ingress": closed}}, namespace=run.namespace)


def open_routes(cluster: Cluster, run: Run) -> None:
    if run.ingress:
        cluster.patch("networkpolicy", "runtime-ingress", {"spec": {"ingress": run.ingress}}, namespace=run.namespace)


def point_backup_at(run: Run, point: str) -> None:
    cases.sql("UPDATE exomem_cloud_cells SET last_backup_snapshot = :'point' WHERE cell_id = :'cell';", cell=run.cell,
        point=point)


# --- steps -----------------------------------------------------------------


def begin(cluster: Cluster, cell: str) -> Run:
    if not restore.CELL_ID_RE.fullmatch(cell):
        raise Stop("not a cell ID")
    namespace, metadata = restore._read_cell_namespace(cluster.kubeconfig, cell)
    image, placement = restore.runtime_of(cluster.get("statefulset", "cell", namespace))
    claim = cluster.get("pvc", CELL_CLAIM, namespace)
    storage_class = claim["spec"]["storageClassName"]
    if (cluster.get("storageclass", storage_class)["provisioner"] == LOCAL_PROVISIONER
            and (metadata.get("annotations") or {}).get(DISPOSABLE) != "true"):
        raise Stop("the cell is on a node's own disk, which has no key of its own; move it first")
    data = cluster.get("secret", "cell-credentials", namespace)["data"]
    run = Run(
        run=secrets.token_hex(4), cell=cell, namespace=namespace, image=image, storage_class=storage_class,
        storage_gib=int(claim["spec"]["resources"]["requests"]["storage"].removesuffix("Gi")), placement=placement,
        stored_key_id="stored" if "b2-key-id" in data else "", old_volume=claim["spec"]["volumeName"])
    run.volume_policy = cluster.get("pv", run.old_volume)["spec"]["persistentVolumeReclaimPolicy"]
    run.folder.mkdir(mode=0o700, parents=True)
    run.save()
    return run


def disks(cluster: Cluster, run: Run) -> tuple[list[dict], dict, str]:
    """The disks of the cell, what cellctl reports about their keys and the node, and the account."""
    row = json.loads(cases.sql("SELECT json_build_object('account', tenant_id, 'custody', custody_observation) "
                               "FROM exomem_cloud_cells WHERE cell_id = :'cell';", cell=run.cell))
    custody = row["custody"] or {}
    classes = json.loads(cluster.kubectl("get", "storageclass", "-o", "json"))["items"]
    found = requests.volumes(
        json.loads(cluster.kubectl("get", "pv", "-o", "json"))["items"], namespace=run.namespace, serving=run.old_volume,
        own_claims=[item_removal.name_of(what, run.run) for what in ("scratch", "clean", RESTORED)], custody=custody,
        local_classes=[each["metadata"]["name"] for each in classes if each["provisioner"] == LOCAL_PROVISIONER])
    return found, custody, row["account"]


def ask(cluster: Cluster, run: Run, earlier: Run | None, **given: object) -> None:
    """Write the request of this run's plan. After an earlier plan it goes on with its case, its lines and its wait."""
    found, custody, account = disks(cluster, run)
    if next(each for each in found if each["serving"])["local"] != (given["free_bytes"] is not None):
        raise Stop("give --free-gib for a cell on a node's own disk, and for no other")
    store = _store(restore.platform_settings(restore._cellctl(cluster.kubeconfig)), run)
    request = requests.first(
        case=part_of(earlier, "request.json")["case"] if earlier else str(uuid.uuid4()), account=account, cell=run.cell,
        repository=store["repo"], disks=found, custody=custody, **given)
    if earlier is not None:
        if earlier.cell != run.cell or earlier.done not in ("planned", "approved"):
            raise Stop("the earlier run is not a plan of this cell that nothing was done with")
        run.wait_from, run.approved_goes = earlier.wait_from, earlier.approved_goes
        request = requests.after(request, part_of(earlier, "operator.json"), run.approved_goes if run.wait_from else None)
    (run.folder / "request.json").write_text(json.dumps(request), encoding="ascii")


def drop(_cluster: Cluster, run: Run) -> None:
    """A plan that nobody carries out. Nothing of the cell changed, and its disks went with the plan."""
    for part in PARTS:
        (run.folder / part).unlink(missing_ok=True)


def plan(cluster: Cluster, run: Run) -> None:
    """Both parts are in the memory of the pod. They come out through one short opening, and the pod ends."""
    document = item_removal.render_job(run.spec(), "plan", run.run, bucket_name="", endpoint="", data_claim=CELL_CLAIM)
    scratch = make_claim(cluster, run, "scratch")
    try:
        with job(cluster, run, document, {"request.json": (run.folder / "request.json").read_text()}) as name:
            def line() -> str:
                status = (cluster.get("job", name, run.namespace) or {}).get("status", {})
                up = status.get("ready") or status.get("failed") or status.get("succeeded")
                return last_line(cluster, run, name) if up else ""

            until(lambda: bool(line()), "the end of the search", document["spec"]["activeDeadlineSeconds"])
            answer = json.loads(line())
            if "code" in answer:
                raise Stop(f"no plan: {json.dumps(answer)}")
            # The opening can run a command in a pod and can read nothing, so the pod is found before it.
            pod = pods_named(cluster, run, name)[0]["metadata"]["name"]
            with opening(run) as execute:
                for part in PARTS[:2]:
                    path = run.folder / part
                    path.write_bytes(execute(pod, "cat", f"{item_removal.OUT_DIR}/{part}"))
                execute(pod, "touch", f"{item_removal.OUT_DIR}/fetched")
            finish(cluster, run, name, 120)
    finally:
        destroy_claim(cluster, run, scratch)
    print(f"plan digest={answer['digest']} blocks={','.join(answer['blocks']) or '-'} open={answer['open']}")
    print(f"parts={run.folder}/owner.age {run.folder}/operator.json")


@contextlib.contextmanager
def opening(run: Run) -> Iterator[Callable[..., bytes]]:
    """A break-glass opening for one fetch. It ends with the fetch, not with its time limit."""
    tool = str(HERE / "cloud_break_glass.sh")
    made = subprocess.run(["bash", tool, "mint", run.cell, run.namespace], text=True, capture_output=True, check=False)
    folder = Path((made.stdout.strip().splitlines() or [""])[-1])
    if made.returncode or not (folder / "kubeconfig").is_file():
        raise Stop("no break-glass opening: " + (made.stderr.strip().splitlines() or [""])[-1])
    fields = dict(line.split("=", 1) for line in (folder / "opening").read_text().splitlines() if "=" in line)

    def execute(target: str, *command: str) -> bytes:
        result = subprocess.run(
            ["kubectl", "--kubeconfig", str(folder / "kubeconfig"), "-n", run.namespace, "exec", target, "--", *command],
            stdin=subprocess.DEVNULL, capture_output=True, check=False, timeout=120)
        if result.returncode:
            raise Stop("the parts of the plan could not be fetched")
        return result.stdout

    try:
        yield execute
    finally:
        end_opening(run, f"break-glass-{fields['opening']}")
        for path in sorted(folder.iterdir()):
            path.unlink()
        folder.rmdir()


def end_opening(run: Run, binding: str) -> None:
    subprocess.run(
        ["bash", "-c", '. "$1" && _break_glass_settings && _break_glass_admin -n "$2" label rolebinding "$3" '
         '"$BREAK_GLASS_TTL_LABEL=0s" --overwrite >/dev/null', "end", str(HERE / "cloud_break_glass.sh"),
         run.namespace, binding], check=False)


def stop(cluster: Cluster, run: Run) -> None:
    """cellctl is paused only for the time in which the cell stops. The flag then keeps it away from this cell alone."""
    restore.check_outside_backup_window(cluster.kubeconfig)
    restore.check_idle(cluster.kubeconfig, run.cell)
    if volume_of(cluster, run, CELL_CLAIM) != run.old_volume:
        raise Stop("the cell serves from another volume than at the plan; make a new plan")
    # The end of an opening deletes every pod in the namespace, and a Job of this run would be one of them.
    bindings = cluster.kubectl("-n", run.namespace, "get", "rolebindings", "-o", "name").split()
    if any(each.partition("/")[2].startswith("break-glass-") for each in bindings):
        raise Stop("a break-glass opening of this cell has not ended yet; run stop again after it")
    # The cell may have got a new release since the plan, and every Job of the run has to be that one.
    run.image, run.placement = restore.runtime_of(cluster.get("statefulset", "cell", run.namespace))
    deployment = restore._cellctl(cluster.kubeconfig)
    replicas = deployment["spec"]["replicas"]
    if not replicas:
        raise Stop("cellctl is already paused; another procedure may own the pause")
    selector = ",".join(f"{key}={value}" for key, value in deployment["spec"]["selector"]["matchLabels"].items())

    def controllers() -> str:
        return cluster.kubectl("-n", restore.CONTROL_NAMESPACE, "get", "pods", "-l", selector, "-o", "name").strip()

    def control(count: int) -> None:
        cluster.kubectl("-n", restore.CONTROL_NAMESPACE, "scale", "deployment", restore.CELLCTL_DEPLOYMENT,
                        f"--replicas={count}")

    control(0)
    try:
        until(lambda: not controllers(), "the pause of cellctl", 300)
        restore.check_idle(cluster.kubeconfig, run.cell)
        hold(run, True)
        try:
            cluster.patch("pv", run.old_volume, {"spec": {"persistentVolumeReclaimPolicy": "Retain"}})
            scale(cluster, run, 0)
            until(lambda: not pods_of(cluster, run), "the stop of the cell", 300)
        except BaseException:
            scale(cluster, run, 1)
            hold(run, False)
            raise
    finally:
        control(replicas)


def keep(cluster: Cluster, run: Run) -> None:
    run.kept_point = back_up(cluster, run, CELL_CLAIM)


def apply(cluster: Cluster, run: Run) -> None:
    request = requests.to_apply(part_of(run, "request.json"), part_of(run, "operator.json"), run.approved_goes,
                                disks(cluster, run)[0])
    for what in ("scratch", "clean"):
        make_claim(cluster, run, what)
    print(json.dumps(phase(cluster, run, "apply", claim=CELL_CLAIM,
                           files={"request.json": json.dumps(request)})))
    run.new_volume = volume_of(cluster, run, item_removal.name_of("clean", run.run))


def clean_backup(cluster: Cluster, run: Run) -> None:
    started = now()  # before the time that the snapshot records, and the cell makes no backup in between
    run.clean_point = back_up(cluster, run, item_removal.name_of("clean", run.run))
    run.clean_at = started


def swap(cluster: Cluster, run: Run) -> None:
    if pods_of(cluster, run):
        raise Stop("a pod still runs in the cell's namespace")
    serve_from(cluster, run, run.new_volume, run.old_volume)


def start(cluster: Cluster, run: Run) -> None:
    close_routes(cluster, run)
    scale(cluster, run, 1)
    wait_ready(cluster, run, 1800)


def verify(cluster: Cluster, run: Run) -> None:
    print(json.dumps(phase(cluster, run, "verify", claim=CELL_CLAIM)))


def open_cell(cluster: Cluster, run: Run) -> None:
    """The case and the pointer go first, so that no recovery from now on can bring the item back."""
    if run.done != "opening":
        mark(run, "retiring", clean_snapshot_id=run.clean_point, clean_snapshot_at=run.clean_at)
        point_backup_at(run, run.clean_point)
        cluster.patch("pv", run.new_volume, {"spec": {"persistentVolumeReclaimPolicy": run.volume_policy}})
    # From here on the owner can save on the new volume, so a step that stops halfway has no way back either.
    run.done = "opening"
    run.save()
    open_routes(cluster, run)
    hold(run, False)
    mark(run, "retiring", live_removed_at=now())


def check_backup(cluster: Cluster, run: Run) -> None:
    claim = make_claim(cluster, run, RESTORED)
    settings = restore.platform_settings(restore._cellctl(cluster.kubeconfig))
    now = dt.datetime.now(dt.UTC)
    document = manifests._render_backup_restore_job(
        run.spec(hold_kind="restore", hold_started_at=now.isoformat()), kind=manifests.JOB_KIND_RESTORE,
        arguments=["--snapshot", run.clean_point], legacy_commands=[], claim_name=claim,
        **_store(settings, run))
    try:
        with job(cluster, run, document) as running:
            finish(cluster, run, running, 960)
        print(json.dumps(phase(cluster, run, RESTORED, claim=claim)))
    finally:
        destroy_claim(cluster, run, claim)
    destroy_claim(cluster, run, item_removal.name_of("scratch", run.run))


def _store(settings: restore.PlatformSettings, run: Run) -> dict[str, str]:
    store = manifests.backup_job_store(settings, stored_key=bool(run.stored_key_id))
    return {"repo": manifests._restic_repo(run.cell, store.pop("bucket_name"), store.pop("endpoint")), **store}


def _points(run: Run, **more: object) -> dict[str, str]:
    return {"points.json": json.dumps({"clean": run.clean_point, **more})}


def list_points(cluster: Cluster, run: Run) -> None:
    run.older = phase(cluster, run, "older", files=_points(run))["older"]
    print("\n".join(run.older))


def retire_points(cluster: Cluster, run: Run) -> None:
    """The flag keeps the hourly backup of this cell away, which would otherwise wait for the same lock."""
    hold(run, True)
    try:
        print(json.dumps(phase(cluster, run, "prune", files=_points(run, older=run.older))))
    finally:
        hold(run, False)


def destroy(cluster: Cluster, run: Run) -> None:
    if volume_of(cluster, run, CELL_CLAIM) != run.new_volume:
        raise Stop("the cell does not serve from the clean volume")
    handle = handle_of(cluster, run.old_volume) if cluster.get("pv", run.old_volume) else ""
    destroy_volume(cluster, run.old_volume)
    drop(cluster, run)
    mark(run, "live_removed")
    print(f"check that the provider no longer lists the volume {handle or '(already gone)'}")


def close(cluster: Cluster, run: Run, versions: str, uploads: str, media_versions: str, media_uploads: str) -> None:
    """Say when the last older copy in both stores ends, and close the case once none is left."""
    if left := leftovers(cluster, run):
        raise Stop(f"the run still has {', '.join(left)}")
    left_in = [cases.expiry(run.cell, json.loads(of), json.loads(open_ones), cases.moment(run.clean_at))
               for of, open_ones in ((versions, uploads), (media_versions, media_uploads))]
    count, day = sum(number for number, _day in left_in), max((ends for _number, ends in left_in if ends), default=None)
    if day is not None:
        known = cases.sql("SELECT expires_on FROM exomem_cloud_removal_cases WHERE case_id = (:'case')::uuid;", case=run.case)
        missed = {"expiry_missed_on": known} if known and known < dt.datetime.now(dt.UTC).date().isoformat() else {}
        mark(run, "awaiting_expiry", expires_on=day.isoformat(), **missed)
        print(f"left={count} ends_by={day}{' MISSED ' + known if missed else ''}")
        raise Waits
    mark(run, "closed", closed_at=now())
    print("left=0; the case is closed")


def back(cluster: Cluster, run: Run) -> None:
    """Start the cell on its old volume, and destroy what the run made."""
    scale(cluster, run, 0)
    until(lambda: not pods_of(cluster, run), "the stop of the cell", 300)
    clean = item_removal.name_of("clean", run.run)
    run.new_volume = run.new_volume or volume_of(cluster, run, clean)
    if run.new_volume:
        serve_from(cluster, run, run.old_volume, run.new_volume)
        if run.kept_point:
            point_backup_at(run, run.kept_point)
    open_routes(cluster, run)
    scale(cluster, run, 1)
    wait_ready(cluster, run, 1800)
    cluster.patch("pv", run.old_volume, {"spec": {"persistentVolumeReclaimPolicy": run.volume_policy}})
    hold(run, False)
    mark(run, "rolled_back", rolled_back_at=now())
    for claim in (clean, item_removal.name_of("scratch", run.run)):
        destroy_claim(cluster, run, claim)
    destroy_volume(cluster, run.new_volume)


class Waits(Exception):
    """The step did its work and has to run again on a later day."""


@dataclass(frozen=True)
class Step:
    do: Callable[..., None]
    after: tuple[str, ...]
    done: str


#: Each step, the states that it may start from, and the state that it leaves. A step that stopped can run again.
STEPS = {
    "approve": Step(approve, ("planned",), "approved"),
    "drop": Step(drop, ("planned", "approved"), "dropped"),
    "accept": Step(accept, ("approved",), "accepted"),
    "stop": Step(stop, ("accepted",), "stopped"),
    "keep": Step(keep, ("stopped",), "kept"),
    "apply": Step(apply, ("kept",), "applied"),
    "clean-backup": Step(clean_backup, ("applied",), "backed-up"),
    "swap": Step(swap, ("backed-up",), "swapped"),
    "start": Step(start, ("swapped",), "started"),
    "verify": Step(verify, ("started",), "verified"),
    "open": Step(open_cell, ("verified", "opening"), "open"),
    "check-backup": Step(check_backup, ("open",), "checked"),
    "list-points": Step(list_points, ("checked", "listed"), "listed"),
    "retire-points": Step(retire_points, ("listed",), "retired"),
    "destroy": Step(destroy, ("retired",), "destroyed"),
    "close": Step(close, ("destroyed", "waiting"), "closed"),
    "back": Step(back, ("stopped", "kept", "applied", "backed-up", "swapped", "started", "verified"), "back"),
}
#: The files that the operator gives to a step, by the name of the option.
FILES = {"close": ("versions", "uploads", "media-versions", "media-uploads")}


#: The words that the operator gives to a step, by the name of the option.
TEXTS = {"plan": ("note", "recipient", "window"), "approve": ("digest", "at", "asked-at", "requester"),
         "accept": ("recipient",)}


def speeds(text: str) -> tuple[int, int, int]:
    fixed, gib, pages = map(int, text.split(","))
    return fixed, gib, pages


def take(cluster: Cluster, run: Run, name: str, **more: str) -> None:
    step = STEPS[name]
    if run.done not in step.after:
        raise Stop(f"{name} follows {' or '.join(step.after)}, and the run is at {run.done}")
    if name != "back" and run.read_back != run.exported:
        raise Stop("the operator's store has not shown the last export yet; run read-back")
    try:
        step.do(cluster, run, **more)
        run.done = step.done
    except Waits:
        run.done = "waiting"
    finally:
        run.save()
    print(f"run={run.run} step={name} at={run.done}")


def leftovers(cluster: Cluster, run: Run) -> list[str]:
    """Each copy of the run that is still there, apart from the volume that the cell serves from."""
    left = [f"claim {what}" for what in ("scratch", "clean", RESTORED)
            if cluster.get("pvc", item_removal.name_of(what, run.run), run.namespace)]
    serving = volume_of(cluster, run, CELL_CLAIM)
    left += [f"volume {volume}" for volume in (run.old_volume, run.new_volume)
             if volume and volume != serving and cluster.get("pv", volume)]
    return left + [f"file {part}" for part in PARTS if (run.folder / part).exists()]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--kubeconfig", default="/etc/rancher/k3s/k3s.yaml")
    steps = parser.add_subparsers(dest="step", required=True)
    for name in ("plan", *STEPS, "read-back", "status"):
        command = steps.add_parser(name)
        command.add_argument("cell" if name == "plan" else "run")
        for option in FILES.get(name, ()):
            command.add_argument(f"--{option}", type=Path, required=True)
        for option in TEXTS.get(name, ()):
            command.add_argument(f"--{option}", required=True)
        if name == "plan":
            command.add_argument("--start", type=dt.date.fromisoformat, required=True, help="the day on which the run may start")
            command.add_argument("--speeds", type=speeds, required=True,
                                 help="seconds for a run, for each GiB and for each thousand pages, as the runbook gives them")
            command.add_argument("--after", help="the run of the plan that this one replaces")
            command.add_argument("--retired", action="append", default=[], metavar="KIND=DAY",
                                 help="a volume of this cell that was deleted earlier and could not be destroyed for sure")
            command.add_argument("--free-gib", type=int, help="the free room of the node, for a cell on a node's own disk")
        if name == "approve":
            command.add_argument("--second-factor", action="store_true",
                                 help="the account had an active second factor seven days before the request")
        if name == "read-back":
            command.add_argument("--file", type=Path, required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    if shutil.which("kubectl") is None:  # the node has only `k3s kubectl`
        tools = STATE / "bin"
        tools.mkdir(mode=0o700, parents=True, exist_ok=True)
        shim = tools / "kubectl"
        shim.write_text('#!/bin/sh\nexec /usr/local/bin/k3s kubectl "$@"\n', encoding="ascii")
        shim.chmod(0o700)
        os.environ["PATH"] = f"{tools}:{os.environ['PATH']}"
    cluster = Cluster(args.kubeconfig)
    try:
        files, texts = ([option.replace("-", "_") for option in of.get(args.step, ())] for of in (FILES, TEXTS))
        more = {name: getattr(args, name).read_text(encoding="utf-8") for name in files}
        more |= {name: getattr(args, name) for name in texts}
        if args.step == "approve":
            more["second_factor"] = args.second_factor
        if args.step == "plan":
            run = begin(cluster, args.cell)
            print(f"run={run.run}")
            earlier = load(args.after) if args.after else None
            ask(cluster, run, earlier, **more, start=args.start, speeds=args.speeds,
                free_bytes=None if args.free_gib is None else args.free_gib * 2**30,
                retired=[tuple(each.split("=", 1)) for each in args.retired])
            plan(cluster, run)
            run.done = "planned"
            run.save()
            if earlier is not None:  # only now, because a plan that fails leaves the earlier one in force
                drop(cluster, earlier)
                earlier.done = "replaced"
                earlier.save()
        elif args.step == "status":
            run = load(args.run)
            print(f"run={run.run} at={run.done} exported={'read back' if run.read_back == run.exported else 'not read back'}")
            print("\n".join(f"left: {each}" for each in leftovers(cluster, run)))
        elif args.step == "read-back":
            read_back(load(args.run), args.file)
        else:
            take(cluster, load(args.run), args.step, **more)
    except (Stop, cases.Refused, ValueError, RuntimeError, OSError) as error:
        print(f"{args.step}: {error}; stop", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
