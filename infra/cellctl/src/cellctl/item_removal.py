"""The Jobs and claims of one item removal (OpenSpec remove-item-from-cloud-cell, task 5).

Only the operator's tool applies these documents. `cellctl` never creates one, and its scope policy refuses them for its
account. Each Job runs one fixed command of the cell's own image. What a phase needs comes as a mounted Secret, so that no
command carries a value.

| Phase    | Volumes                                                | Repository credential |
|----------|--------------------------------------------------------|-----------------------|
| plan     | the cell's volume, read-only, beside the serving pod   | no                    |
| apply    | the old volume, read-only, and the new one             | no                    |
| verify   | the new volume, read-only, beside the serving pod      | no                    |
| restored | a restore of the clean backup, read-only               | no                    |
| older    | none                                                   | yes                   |
| prune    | none                                                   | yes                   |

Temporary files and the cache of each phase are in memory, so no word of the account reaches the node's own disk. Larger
files go to the scratch claim of the run, which the run destroys.
"""

from __future__ import annotations

import re

from . import manifests
from .manifests import CellManifestSpec

JOB_KIND = "item-removal"
#: The label of a phase that reads the account. It is not the label of a Job kind, so no policy gives such a pod a way
#: out, and the default one refuses all of its traffic.
DATA_LABEL = "exomem.io/item-removal"
DATA_PHASES = ("plan", "apply", "verify", "restored")
REPOSITORY_PHASES = ("older", "prune")
REQUEST_DIR = "/run/evermatter/cell-remove"
NEW_DATA_DIR, SCRATCH_DIR, OUT_DIR = "/new", "/removal", "/out"
#: The phases that read a serving cell's volume run on its node.
_BESIDE_THE_CELL = ("plan", "verify")
#: A whole read of every pack of the repository takes the longest.
_DEADLINE_SECONDS = {"plan": 5400, "apply": 5400, "verify": 5400, "restored": 7200, "older": 900, "prune": 21600}
_RUN_ID = re.compile(r"[0-9a-f]{8}")


def name_of(what: str, run: str) -> str:
    """The name of a Job, claim or Secret of this run. Nothing else in a cell's namespace has such a name."""
    if not _RUN_ID.fullmatch(run):
        raise ValueError("a run is named by eight hexadecimal digits")
    return f"item-removal-{what}-{run}"


def command_of(phase: str) -> list[str]:
    if phase not in (*DATA_PHASES, *REPOSITORY_PHASES):
        raise ValueError(f"no phase {phase!r}")
    return manifests._cell_command(["exomem", "cell-remove", phase], scratch=False)


def render_claim(spec: CellManifestSpec, what: str, run: str) -> dict:
    """An empty claim of the cell's own class and size, so that it is encrypted with the cell's passphrase."""
    claim = manifests.render_pvc(spec)
    claim["metadata"] = {"name": name_of(what, run), "namespace": spec.namespace, "labels": manifests._labels(spec)}
    return claim


def render_quota(spec: CellManifestSpec) -> dict:
    """The cell's quota with room for the claims of a run. `cellctl` puts its own back when it manages the cell again."""
    quota = manifests.render_resource_quota(spec)
    hard = quota["spec"]["hard"]
    hard["persistentvolumeclaims"] = str(int(hard["persistentvolumeclaims"]) + 2)
    hard["requests.storage"] = f"{int(hard['requests.storage'].removesuffix('Gi')) + 2 * spec.storage_gib}Gi"
    return quota


def render_request(spec: CellManifestSpec, run: str, files: dict[str, str]) -> dict:
    return {
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
        "metadata": {"name": name_of("request", run), "namespace": spec.namespace,
                     "labels": {manifests.JOB_KIND_LABEL: JOB_KIND}},
        "stringData": files,
    }


def render_job(
    spec: CellManifestSpec, phase: str, run: str, *, bucket_name: str, endpoint: str, data_claim: str = "",
    backup_endpoint: str = "", backup_bucket: str = "",
) -> dict:
    """The Job of one phase. `data_claim` names the claim that the phase reads at /data."""
    command = command_of(phase)
    with_data = phase in DATA_PHASES
    pod = manifests._job_pod_spec(
        spec, job_kind=JOB_KIND, command=command, data_read_only=True,
        repo="" if with_data else manifests._restic_repo(spec.cell_id, bucket_name, endpoint))
    container = pod["containers"][0]
    if with_data:
        if not data_claim:
            raise ValueError("name the claim that the phase reads")
        # No variable of the repository, its password included.
        container["env"] = [{"name": "TMPDIR", "value": "/tmp"}]
    else:
        manifests._with_backup_anchors(pod, spec, backup_endpoint, backup_bucket)
    memory = {"medium": "Memory", "sizeLimit": "512Mi"}
    mounts = [("tmp", "/tmp", False), ("cache", "/cache", False), ("request", REQUEST_DIR, True)]
    volumes: list[dict] = [
        {"name": "tmp", "emptyDir": dict(memory)}, {"name": "cache", "emptyDir": dict(memory)},
        {"name": "request", "secret": {"secretName": name_of("request", run), "defaultMode": 0o440}},
    ]
    if with_data:
        mounts += [("data", "/data", True), ("removal", SCRATCH_DIR, False)]
        # Beside the serving cell the volume is mounted for writing already, and the driver refuses a second mount that
        # is read-only. There only the container's own mount is read-only.
        volumes += [_claim("data", data_claim, read_only=phase not in _BESIDE_THE_CELL), _claim("removal", name_of("scratch", run))]
    if phase == "plan":
        mounts.append(("out", OUT_DIR, False))
        volumes.append({"name": "out", "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"}})
    if phase == "apply":
        mounts.append(("new", NEW_DATA_DIR, False))
        volumes.append(_claim("new", name_of("clean", run)))
    container["volumeMounts"] = [
        {"name": name, "mountPath": path, **({"readOnly": True} if read_only else {})} for name, path, read_only in mounts]
    pod["volumes"] = volumes
    if phase in _BESIDE_THE_CELL:
        pod["affinity"] = manifests._beside_serving_pod()
    labels = ({DATA_LABEL: phase} if with_data else
              {**manifests._selector_labels(spec), manifests.JOB_KIND_LABEL: JOB_KIND})
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": name_of(phase, run), "namespace": spec.namespace,
                     "labels": {**manifests._labels(spec), manifests.JOB_KIND_LABEL: JOB_KIND}},
        "spec": {
            "backoffLimit": 0, "activeDeadlineSeconds": _DEADLINE_SECONDS[phase],
            "template": {"metadata": {"labels": labels}, "spec": pod},
        },
    }


def _claim(volume: str, claim: str, *, read_only: bool = False) -> dict:
    return {"name": volume, "persistentVolumeClaim": {"claimName": claim, "readOnly": read_only}}
