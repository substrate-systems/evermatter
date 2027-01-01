"""Restore resources for the Cloud operator procedures, rendered by cellctl.

The export runbook (docs/runbooks/cloud-operator-export.md), the restore
runbook (docs/runbooks/cloud-operator-restore.md) and
infra/scripts/cloud_restore.sh all render through this file. It uses cellctl's
own `render_cell_manifests` and `render_restore_job` from the same release
tree, so a restore applies what that release's cellctl would. It reaches the
cluster through `kubectl --kubeconfig KUBECONFIG`, the node's admin kubeconfig, because
break-glass serves exec alone. It takes the source Secret into process memory only and
never prints it.

    scratch                restore a snapshot into a new scratch namespace beside the cell
    in-place               restore a snapshot onto the stopped cell's own volume
    preview                verify the selected backup and read the operator's restore destination
    helper-pod             start a pod on the cell's volume or a scratch volume
    original-offer-job     offer one original from a snapshot to the serving cell, through a Job that mounts no vault
    idle                   exit 0 only when the cell has no conflicting Job or hold
    running-pods           print the Pods that could still use the cell volume
    outside-backup-window  exit 0 only outside the live cellctl's nightly backup window
    backup-paths           print the paths a backup covers and a restore rewrites
    exclude-patterns       print the patterns a backup excludes, one per line
    restore-job-selector   print the label selector of cellctl's restore Jobs
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

# The renderer comes from the same release tree as this file, never from an
# installed cellctl, so one reviewed commit fixes both. cellctl takes the cell
# names from the key custodian package, which the same tree holds.
sys.path[:0] = [str(Path(__file__).resolve().parents[1] / package / "src") for package in ("cellctl", "key-custodian")]

from cellctl.backup_window import (  # noqa: E402
    DEFAULT_BACKUP_WINDOW,
    parse_backup_window,
    within_backup_window,
)

# The two private security-context helpers are cellctl's own, so the helper
# pods match what Pod Security and cell admission already admit for its Jobs.
from cellctl.manifests import (  # noqa: E402
    BACKUP_PATHS,
    CLOUD_CELL_LABEL,
    HOLD_ANNOTATION,
    JOB_KIND_LABEL,
    JOB_KIND_ORIGINAL_OFFER,
    JOB_KIND_RESTIC_VERIFY,
    JOB_KIND_RESTORE,
    OBJECT_STORE_KEY_SECRET,
    ORIGINAL_OFFER_NAME,
    ORIGINAL_OFFER_REQUEST_FIELDS,
    RESTIC_VERIFICATION_JOB_NAME_RE,
    RESTORE_HELPER_LABELS,
    SCRATCH_OF_LABEL,
    SNAPSHOT_ID_RE,
    STATE_BACKUP_EXCLUDES,
    CellManifestSpec,
    _container_security_context,
    _pod_security_fields,
    _restic_repo,
    backup_job_store,
    is_restic_verification_pod_spec,
    render_cell_manifests,
    render_original_offer_job,
    render_restore_job,
    render_scratch_namespace,
)
from cellctl.storage_config import parse_storage_config  # noqa: E402
from keycustodian.cells import CELL_ID_RE, namespace_names  # noqa: E402

DIGEST_IMAGE_RE = re.compile(r"@sha256:[a-f0-9]{64}$")
RUNTIME_CONTAINER = "exomem"  # the runtime container cellctl's render_statefulset names
# Fixed by the platform chart: values.schema.json pins cellctl.namespace, and
# templates/cellctl.yaml names the Deployment.
CONTROL_NAMESPACE, CELLCTL_DEPLOYMENT = "exomem-cloud", "cellctl"
POD_NAME_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")  # a DNS-1123 label
# The cell documents a scratch restore needs: the volume, the credentials the
# Job reads, and the policies that confine it. Never the StatefulSet, Service
# or quota, so the scratch namespace can never start a runtime.
SCRATCH_DOCUMENTS = {
    ("NetworkPolicy", "default-deny"),
    ("NetworkPolicy", "job-egress"),
    ("Secret", "cell-credentials"),
    ("PersistentVolumeClaim", "cell-data"),
}
# Pod phases in which a pod no longer runs and so no longer uses the volume.
FINISHED_PHASES = {"Succeeded", "Failed"}
WORKLOAD_REQUEST_SECONDS = 10
WORKLOAD_COMMAND_SECONDS = 12
SNAPSHOT_CHECK_SECONDS = 30
# `exomem cell-original-offer` serves the kinds of a stored original that an operator can restore: bytes, not Source text.
OFFER_KINDS = ("file", "blob")


@dataclass(frozen=True)
class PlatformSettings:
    """What the live cellctl Deployment hands its own backup and restore Jobs. The field names
    are cellctl's own, so cellctl's `backup_job_store` picks a cell's store from them."""

    object_storage_bucket: str
    object_storage_endpoint: str
    cell_data_backup_bucket: str
    cell_data_endpoint: str
    job_egress_except: tuple[str, ...]
    # True when the live cellctl renders closed pod templates. Its Jobs then carry no `sh -c` fallback, and the
    # restore Jobs must match, because the retention floor admits only the closed commands.
    enforce_pod_templates: bool = False
    store_backup_checks: bool = False


def _kubectl(
    kubeconfig: str, *args: str, payload: str | None = None, quiet: bool = False, timeout: int | None = None,
) -> str:
    try:
        result = subprocess.run(
            ["kubectl", "--kubeconfig", kubeconfig, *args], input=payload, text=True, capture_output=True,
            check=False, timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"kubectl {' '.join(args)} timed out") from error
    if result.returncode:
        # A Secret apply can echo its payload in an error; say only what failed.
        detail = "" if quiet else ": " + (result.stderr.strip().splitlines() or [""])[-1]
        raise RuntimeError(f"kubectl {' '.join(args)} failed{detail}")
    return result.stdout


def _find(kubeconfig: str, kind: str, name: str) -> dict | None:
    """The cluster-scoped object, or None only when Kubernetes answers NotFound. Any other failure raises."""
    out = _kubectl(kubeconfig, "get", kind, name, "--ignore-not-found", "-o", "json",
                   f"--request-timeout={WORKLOAD_REQUEST_SECONDS}s", timeout=WORKLOAD_COMMAND_SECONDS)
    return json.loads(out) if out.strip() else None


def _get(kubeconfig: str, kind: str, name: str, namespace: str | None = None) -> dict:
    args = (["-n", namespace] if namespace else []) + ["get", kind, name, "-o", "json"]
    return json.loads(_kubectl(kubeconfig, *args, f"--request-timeout={WORKLOAD_REQUEST_SECONDS}s",
                               timeout=WORKLOAD_COMMAND_SECONDS))


def _apply(kubeconfig: str, document: dict, field_manager: str) -> None:
    _kubectl(
        kubeconfig, "apply", "--server-side", f"--field-manager={field_manager}", "-f", "-",
        payload=json.dumps(document), quiet=document["kind"] == "Secret",
    )


def check_arguments(cell_id: str, snapshot: str, scratch: str | None = None) -> None:
    if not CELL_ID_RE.fullmatch(cell_id):
        raise ValueError("not a cell ID")
    if not SNAPSHOT_ID_RE.fullmatch(snapshot):
        raise ValueError("not a restic snapshot ID")
    if scratch is not None:
        _check_scratch(cell_id, scratch)


def _check_scratch(cell_id: str, scratch: str) -> None:
    if not re.fullmatch(rf"exo-scratch-{cell_id}-[0-9a-f]{{8}}", scratch):
        raise ValueError("the scratch namespace must be exo-scratch-<cell ID>-<8 hex>")


def runtime_of(statefulset: dict) -> tuple[str, dict]:
    """The digest-pinned image and the placement of a cell's runtime pod.

    The image comes from the StatefulSet, not a running pod, so a restore also
    works for a cell whose runtime cannot start.
    """

    pod = statefulset["spec"]["template"]["spec"]
    image = next((c["image"] for c in pod["containers"] if c["name"] == RUNTIME_CONTAINER), "")
    if not DIGEST_IMAGE_RE.search(image):
        raise ValueError("the cell image is not pinned by digest")
    # cellctl spreads a cell's placement into the pod spec as exactly these
    # two Kubernetes fields (manifests.dedicated_placement and
    # reconcile.workload_for_cell); its own restore Job carries the same.
    placement = {key: pod[key] for key in ("nodeSelector", "tolerations") if pod.get(key)}
    return image, placement


def scratch_documents(
    *, cell_id: str, scratch: str, snapshot: str, image: str, storage_gib: int,
    credential: dict[str, str], settings: PlatformSettings, started_at: str,
    storage_class: str, object_store_key: dict | None = None,
) -> list[dict]:
    """The scratch namespace's documents and the restore Job, in apply order.

    The namespace carries `exomem.io/scratch-of` and no `exomem.io/cloud-cell`
    label, so cellctl never treats it as a cell. The scratch volume takes the
    source volume's class and passphrase, so it keeps the source's encryption.
    An old cell's stored key rides in its Secret; a custodian-provisioned cell
    has none, so its `object_store_key` Secret is copied into the scratch
    namespace for the restore Job to read, as the cell's own Jobs do.
    """

    spec = CellManifestSpec(
        cell_id=cell_id, image=image, replicas=0, read_only=False,
        storage_gib=storage_gib, storage_class=storage_class,
        bearer_current=secrets.token_urlsafe(32),
        backup_password=credential["backup-password"],
        volume_passphrase=credential.get("encryption-passphrase", ""),
        b2_key_id=credential.get("b2-key-id", ""), b2_key_secret=credential.get("b2-key-secret", ""),
        store_backup_checks=settings.store_backup_checks,
        hold_kind="restore", hold_started_at=started_at,
        job_egress_except=settings.job_egress_except, enforce_pod_templates=settings.enforce_pod_templates,
    )
    documents = []
    for document in render_cell_manifests(spec):
        if document["kind"] == "Namespace":
            documents.append(render_scratch_namespace(document, scratch, cell_id))
            continue
        document["metadata"]["namespace"] = scratch
        if (document["kind"], document["metadata"]["name"]) in SCRATCH_DOCUMENTS:
            if document["kind"] == "Secret":
                document["data"].pop("cell-token")
            documents.append(document)
    if len(documents) != len(SCRATCH_DOCUMENTS) + 1 or documents[0]["kind"] != "Namespace":
        raise RuntimeError("cellctl no longer renders the documents a scratch restore needs")
    if not spec.b2_key_id:
        if object_store_key is None:
            raise ValueError("the cell has no stored object-store key and no custodian key Secret")
        documents.append({
            "apiVersion": "v1", "kind": "Secret", "type": object_store_key.get("type", "Opaque"),
            "metadata": {"name": OBJECT_STORE_KEY_SECRET, "namespace": scratch,
                         "labels": {SCRATCH_OF_LABEL: cell_id}},
            "data": object_store_key["data"],
        })
    job = render_restore_job(spec, **backup_job_store(settings, stored_key=bool(spec.b2_key_id)), snapshot_id=snapshot)
    job["metadata"]["namespace"] = scratch
    return [*documents, job]


def _validated_cell_namespace(cell_id: str, namespace: str) -> str:
    if namespace not in namespace_names(cell_id):
        raise ValueError("the namespace must be one of the cell's names")
    return namespace


def in_place_job(
    *, cell_id: str, namespace: str, statefulset: dict, snapshot: str, settings: PlatformSettings, started_at: str,
    stored_key_id: str = "",
) -> dict:
    """The restore Job for the cell's own namespace and volume, placed where
    the cell's runtime runs. The Job reads the cell's key by Secret reference:
    an old cell's stored key from its own Secret, else the custodian's key."""

    image, placement = runtime_of(statefulset)
    spec = CellManifestSpec(
        cell_id=cell_id, image=image, replicas=0, read_only=False, placement=placement,
        store_backup_checks=settings.store_backup_checks,
        hold_kind="restore", hold_started_at=started_at, b2_key_id=stored_key_id,
        enforce_pod_templates=settings.enforce_pod_templates,
    )
    namespace = _validated_cell_namespace(cell_id, namespace)
    job = render_restore_job(spec, **backup_job_store(settings, stored_key=bool(stored_key_id)), snapshot_id=snapshot)
    job["metadata"]["namespace"] = namespace
    return job


def helper_pod(*, cell_id: str, namespace: str, statefulset: dict, name: str, scratch: str | None = None) -> dict:
    """A pod that mounts a volume for the restore tools to exec into: the
    cell's own volume, or the scratch volume when `scratch` names it.

    On the cell's volume it runs where cellctl's restore Job and the cell run,
    so the volume never moves between nodes during the downtime. The scratch
    restore Job runs unplaced (scratch_documents), so its verify pod does too,
    which keeps it off a dedicated node where the live cell runs.
    """

    if not POD_NAME_RE.fullmatch(name):
        raise ValueError("not a pod name")
    namespace = _validated_cell_namespace(cell_id, namespace)
    image, placement = runtime_of(statefulset)
    if scratch is not None:
        _check_scratch(cell_id, scratch)
    read_only = scratch is not None
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "namespace": scratch or namespace,
            "labels": dict(RESTORE_HELPER_LABELS),
        },
        "spec": {
            **({} if read_only else placement),
            "restartPolicy": "Never",
            **_pod_security_fields(),
            # The helper keeps no state; its python3 runs as PID 1 and ignores
            # SIGTERM, so the default 30 s grace would add to every delete.
            "terminationGracePeriodSeconds": 1,
            "containers": [
                {
                    "name": "helper",
                    "image": image,
                    "imagePullPolicy": "IfNotPresent",
                    "command": ["python3", "-c", "import time; time.sleep(3600)"],
                    "resources": {
                        "requests": {"cpu": "100m", "memory": "256Mi"},
                        "limits": {"cpu": "1", "memory": "1Gi"},
                    },
                    "securityContext": _container_security_context(),
                    "volumeMounts": [{"name": "data", "mountPath": "/data", "readOnly": read_only}],
                }
            ],
            "volumes": [
                {"name": "data", "persistentVolumeClaim": {"claimName": "cell-data", "readOnly": read_only}}
            ],
        },
    }


def _cellctl(kubeconfig: str) -> dict:
    return _get(kubeconfig, "deployment", CELLCTL_DEPLOYMENT, CONTROL_NAMESPACE)


def _cellctl_env(deployment: dict) -> dict[str, str]:
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e["value"] for e in container.get("env", []) if "value" in e}


def backup_window_of(deployment: dict) -> tuple[int, int]:
    """The window the live cellctl backs up in, as cellctl's main reads it."""

    raw = _cellctl_env(deployment).get("CELLCTL_BACKUP_WINDOW")
    return parse_backup_window(raw) if raw is not None else DEFAULT_BACKUP_WINDOW


def platform_settings(deployment: dict) -> PlatformSettings:
    env = _cellctl_env(deployment)
    stores = (
        (env["CELLCTL_B2_BUCKET_NAME"], env["CELLCTL_B2_ENDPOINT"]),
        (env["CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME"], env["CELLCTL_CELL_DATA_ENDPOINT"]),
    )
    for bucket, endpoint in stores:
        if not bucket or urlparse(endpoint).scheme != "https" or not urlparse(endpoint).hostname:
            raise ValueError("cellctl's object store settings are incomplete")
    except_cidrs = tuple(env["CELLCTL_JOB_EGRESS_EXCEPT"].split(","))
    for cidr in except_cidrs:
        ipaddress.ip_network(cidr)
    (founder_bucket, founder_endpoint), (cell_data_bucket, cell_data_endpoint) = stores
    return PlatformSettings(
        object_storage_bucket=founder_bucket, object_storage_endpoint=founder_endpoint,
        cell_data_backup_bucket=cell_data_bucket, cell_data_endpoint=cell_data_endpoint,
        job_egress_except=except_cidrs,
        store_backup_checks=env.get("CELLCTL_STORE_BACKUP_CHECKS") == "true",
        enforce_pod_templates=env.get("CELLCTL_ENFORCE_POD_TEMPLATES") == "true",
    )


def _read_cell_namespace(kubeconfig: str, cell_id: str) -> tuple[str, dict]:
    existing: list[tuple[str, dict]] = []
    for source in namespace_names(cell_id):
        if (namespace := _find(kubeconfig, "namespace", source)) is not None:
            existing.append((source, namespace["metadata"]))
    if len(existing) != 1:
        names = " or ".join(namespace_names(cell_id))
        raise ValueError(f"exactly one of {names} must exist; check both namespaces")
    source, metadata = existing[0]
    if metadata.get("labels", {}).get(CLOUD_CELL_LABEL) != cell_id:
        raise ValueError(f"the cell namespace {source} does not carry {CLOUD_CELL_LABEL}={cell_id}")
    return source, metadata


def _check_cell_namespace(kubeconfig: str, cell_id: str) -> str:
    return _read_cell_namespace(kubeconfig, cell_id)[0]


def _cell_data_claim(kubeconfig: str, namespace: str) -> dict:
    return _get(kubeconfig, "pvc", "cell-data", namespace)


def _verify_restore_snapshot(repository: str, snapshot: str) -> str:
    """The time that the snapshot itself records, or a refusal when it cannot be read."""
    if os.environ.get("RESTIC_REPOSITORY") != repository or os.environ.get("RESTIC_REPOSITORY_FILE"):
        raise ValueError("set RESTIC_REPOSITORY to the selected cell's repository under existing backup custody")
    try:
        result = subprocess.run(
            ["restic", "--no-lock", "--no-cache", "cat", "snapshot", snapshot],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            timeout=SNAPSHOT_CHECK_SECONDS, check=False,
        )
    except FileNotFoundError:
        raise RuntimeError("install the release's restic binary to check the selected snapshot") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("repository check timed out, retry with working access to the selected repository") from None
    if result.returncode:
        raise ValueError("cannot read the full snapshot ID from the selected repository, check the ID and credentials")
    return json.loads(result.stdout)["time"]


def restore_preview(
    kubeconfig: str, cell_id: str, snapshot: str, endpoint: str, bucket: str, generation: str,
) -> dict:
    """Read the selected snapshot and current binding under the operator's existing access."""
    check_arguments(cell_id, snapshot)
    try:
        repository_endpoint = urlparse(endpoint)
        repository_port = repository_endpoint.port
    except ValueError:
        raise ValueError("a backup endpoint must be an HTTPS origin") from None
    if (repository_endpoint.scheme != "https" or not repository_endpoint.hostname or repository_port == 0
            or repository_endpoint.username is not None or repository_endpoint.password is not None
            or repository_endpoint.path not in ("", "/") or repository_endpoint.query or repository_endpoint.fragment):
        raise ValueError("a backup endpoint must be an HTTPS origin")
    # S3 bucket names are one URL path segment.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,62}", bucket):
        raise ValueError("a backup bucket name is required")
    try:
        repository_generation = generation if generation == "legacy" else int(generation)
    except ValueError:
        raise ValueError("the repository generation must be a positive safe integer") from None
    if isinstance(repository_generation, int) and not 0 < repository_generation <= (1 << 53) - 1:
        raise ValueError("the repository generation must be a positive safe integer")

    namespace, namespace_metadata = _read_cell_namespace(kubeconfig, cell_id)
    claim = _cell_data_claim(kubeconfig, namespace)
    if claim["status"]["phase"] != "Bound":
        raise ValueError("the target claim is not bound")
    volume = _get(kubeconfig, "pv", claim["spec"]["volumeName"])
    claim_metadata, volume_metadata = claim["metadata"], volume["metadata"]
    if any(item.get("deletionTimestamp") for item in (namespace_metadata, claim_metadata, volume_metadata)):
        raise ValueError("the target namespace, claim or volume is being removed")
    binding = volume["spec"]["claimRef"]
    if (binding["namespace"], binding["name"], binding["uid"]) != (
        namespace, claim_metadata["name"], claim_metadata["uid"],
    ):
        raise ValueError("the volume no longer binds the selected claim")
    csi = volume["spec"]["csi"]
    if not csi["driver"] or not csi["volumeHandle"]:
        raise ValueError("the bound volume has no CSI identity")
    endpoint = endpoint.rstrip("/")
    repository = _restic_repo(
        cell_id, bucket, endpoint, generation=repository_generation if isinstance(repository_generation, int) else None,
    )
    taken_at = _verify_restore_snapshot(repository, snapshot)
    return {
        "action": "preview",
        "cell_id": cell_id,
        "source": {
            "endpoint": endpoint, "bucket": bucket, "generation": repository_generation,
            "snapshot_id": snapshot, "taken_at": taken_at,
        },
        "destination": {
            "namespace_uid": str(uuid.UUID(namespace_metadata["uid"])),
            "claim_uid": str(uuid.UUID(claim_metadata["uid"])),
            "volume_uid": str(uuid.UUID(volume_metadata["uid"])),
            "csi_driver": csi["driver"],
            "csi_volume_handle": csi["volumeHandle"],
        },
    }


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def apply_scratch(kubeconfig: str, cell_id: str, snapshot: str, scratch: str, field_manager: str) -> None:
    check_arguments(cell_id, snapshot, scratch)
    if _kubectl(kubeconfig, "get", "namespace", scratch, "--ignore-not-found", "-o", "name").strip():
        raise ValueError(f"{scratch} already exists")
    source = _check_cell_namespace(kubeconfig, cell_id)
    pvc = _cell_data_claim(kubeconfig, source)
    deployment = _cellctl(kubeconfig)
    # The classes the live cellctl binds cell volumes to; a scratch volume takes the source's.
    storage = parse_storage_config(_cellctl_env(deployment).get("CELLCTL_CELL_STORAGE"))
    storage_class = pvc["spec"]["storageClassName"]
    if storage_class not in storage.classes:
        raise ValueError(f"the cell's volume class {storage_class} is not a cell class the live cellctl configures")
    # A local-storage cell recovers through the node-loss runbook; nothing here has restored one.
    if storage.is_local(storage_class):
        raise ValueError(f"the cell's volume is in the local class {storage_class}")
    size = pvc["spec"]["resources"]["requests"]["storage"]
    if not re.fullmatch(r"[1-9][0-9]*Gi", size):
        raise ValueError("the cell's volume size is not whole GiB")
    image, _ = runtime_of(_get(kubeconfig, "statefulset", "cell", source))
    data = _get(kubeconfig, "secret", "cell-credentials", source)["data"]
    credential = {
        key: base64.b64decode(data[key], validate=True).decode()
        for key in ("backup-password", "encryption-passphrase", "b2-key-id", "b2-key-secret") if key in data
    }
    object_store_key = None
    if not credential.get("b2-key-id"):
        object_store_key = _get(kubeconfig, "secret", OBJECT_STORE_KEY_SECRET, source)
    documents = scratch_documents(
        cell_id=cell_id, scratch=scratch, snapshot=snapshot, image=image, storage_gib=int(size[:-2]),
        credential=credential, settings=platform_settings(deployment), started_at=_now(),
        storage_class=storage_class, object_store_key=object_store_key,
    )
    for document in documents:
        _apply(kubeconfig, document, field_manager)
    print(f"scratch={scratch} restore_job={documents[-1]['metadata']['name']} image={image}")


def apply_in_place(kubeconfig: str, cell_id: str, snapshot: str, field_manager: str) -> None:
    check_arguments(cell_id, snapshot)
    source = _check_cell_namespace(kubeconfig, cell_id)
    statefulset = _get(kubeconfig, "statefulset", "cell", source)
    deployment = _cellctl(kubeconfig)
    # restic's --delete under a running runtime would rewrite a live vault, and
    # a running cellctl would start the runtime again mid-restore. Refuse
    # unless both are scaled to zero and no pod still runs beside the volume.
    if statefulset["spec"].get("replicas") != 0 or deployment["spec"].get("replicas") != 0:
        raise ValueError("the cell and cellctl must both be scaled to zero")
    if _running_pods(kubeconfig, source, statefulset=statefulset):
        raise ValueError("a pod still runs in the cell namespace")
    data = _get(kubeconfig, "secret", "cell-credentials", source)["data"]
    stored_key_id = base64.b64decode(data["b2-key-id"], validate=True).decode() if "b2-key-id" in data else ""
    job = in_place_job(
        cell_id=cell_id, namespace=source, statefulset=statefulset, snapshot=snapshot,
        settings=platform_settings(deployment), started_at=_now(), stored_key_id=stored_key_id,
    )
    _apply(kubeconfig, job, field_manager)
    print(job["metadata"]["name"])


def offer_request_variables() -> dict[str, str]:
    """The offer's request, from `OFFER_<FIELD>` environment variables, so the path reaches no argument list."""
    request = {field: os.environ.get(f"OFFER_{field.upper()}", "") for field in ORIGINAL_OFFER_REQUEST_FIELDS}
    if not SNAPSHOT_ID_RE.fullmatch(request["snapshot"]):
        raise ValueError("OFFER_SNAPSHOT must be a restic snapshot ID")
    if request["kind"] not in OFFER_KINDS:
        raise ValueError("OFFER_KIND must be file or blob; the operator cannot restore a text original")
    if not SNAPSHOT_ID_RE.fullmatch(request["sha256"]):  # a SHA-256 and a snapshot ID share one 64-hex shape
        raise ValueError("OFFER_SHA256 must be a lowercase SHA-256")
    if not request["path"]:
        raise ValueError("OFFER_PATH must be the original's vault-relative path")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+(?:Z|[+-][0-9]{2}:[0-9]{2})", request["not_before"]):
        raise ValueError("OFFER_NOT_BEFORE must be the time that cloud_removal_cases.py floor prints")
    return request


def original_offer_documents(
    *, cell_id: str, namespace: str, statefulset: dict, settings: PlatformSettings, request: dict[str, str],
    stored_key_id: str = "",
) -> list[dict]:
    """The request Secret and the offer Job for the cell's own namespace, in apply order. The Job runs beside the
    serving pod, on the image of its StatefulSet, and mounts the volume's host root alone."""

    image, placement = runtime_of(statefulset)
    spec = CellManifestSpec(
        cell_id=cell_id, image=image, replicas=1, read_only=False, placement=placement, b2_key_id=stored_key_id,
        enforce_pod_templates=settings.enforce_pod_templates,
    )
    secret = {
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
        "metadata": {"name": ORIGINAL_OFFER_NAME, "namespace": spec.namespace,
                     "labels": {JOB_KIND_LABEL: JOB_KIND_ORIGINAL_OFFER}},
        "stringData": request,
    }
    job = render_original_offer_job(spec, **backup_job_store(settings, stored_key=bool(stored_key_id)))
    documents = [secret, job]
    namespace = _validated_cell_namespace(cell_id, namespace)
    for document in documents:
        document["metadata"]["namespace"] = namespace
    return documents


def apply_original_offer(kubeconfig: str, cell_id: str, field_manager: str) -> None:
    if not CELL_ID_RE.fullmatch(cell_id):
        raise ValueError("not a cell ID")
    request = offer_request_variables()
    source = _check_cell_namespace(kubeconfig, cell_id)
    # A finished Job that stays would answer the wait below for a request it never served.
    if _kubectl(kubeconfig, "-n", source, "get", "job", ORIGINAL_OFFER_NAME, "--ignore-not-found", "-o", "name").strip():
        raise ValueError(f"a previous {ORIGINAL_OFFER_NAME} Job is still in the cell namespace; run the runbook's second block")
    statefulset = _get(kubeconfig, "statefulset", "cell", source)
    data = _get(kubeconfig, "secret", "cell-credentials", source)["data"]
    stored_key_id = base64.b64decode(data["b2-key-id"], validate=True).decode() if "b2-key-id" in data else ""
    documents = original_offer_documents(
        cell_id=cell_id, namespace=source, statefulset=statefulset, settings=platform_settings(_cellctl(kubeconfig)),
        request=request, stored_key_id=stored_key_id,
    )
    for document in documents:
        _apply(kubeconfig, document, field_manager)
    print(documents[-1]["metadata"]["name"])


def apply_helper_pod(kubeconfig: str, cell_id: str, name: str, field_manager: str, scratch: str | None) -> None:
    if not CELL_ID_RE.fullmatch(cell_id):
        raise ValueError("not a cell ID")
    source = _check_cell_namespace(kubeconfig, cell_id)
    pod = helper_pod(
        cell_id=cell_id, namespace=source, statefulset=_get(kubeconfig, "statefulset", "cell", source), name=name,
        scratch=scratch
    )
    _apply(kubeconfig, pod, field_manager)


def _verifier_label(document: dict) -> bool:
    return (document["metadata"].get("labels") or {}).get(JOB_KIND_LABEL) == JOB_KIND_RESTIC_VERIFY


def _verifier_spec(pod: dict, image_repository: str) -> bool:
    if not is_restic_verification_pod_spec(pod):
        return False
    image = pod["containers"][0].get("image", "")
    return bool(DIGEST_IMAGE_RE.search(image) and image.rpartition("@")[0] == image_repository)


def _verifier_pod(pod: dict, image_repository: str) -> bool:
    metadata = pod["metadata"]
    labels = metadata.get("labels") or {}
    name = labels.get("batch.kubernetes.io/job-name", "")
    uid = labels.get("batch.kubernetes.io/controller-uid")
    if not isinstance(uid, str) or not uid:
        return False
    owners = metadata.get("ownerReferences") or []
    # When Kubernetes orphans a Pod, it removes the Job owner reference and retains Job labels.
    return (_verifier_label(pod) and bool(RESTIC_VERIFICATION_JOB_NAME_RE.fullmatch(name))
            and (not owners or any(_job_owner(owner, name, uid) for owner in owners))
            and _verifier_spec(pod["spec"], image_repository))


def _job_owner(owner: dict, name: str, uid: str) -> bool:
    return (owner.get("apiVersion") == "batch/v1" and owner.get("kind") == "Job"
            and owner.get("name") == name and owner.get("uid") == uid and owner.get("controller") is True)


def _list_workloads(kubeconfig: str, namespace: str, kind: str) -> list[dict]:
    return json.loads(_kubectl(kubeconfig, "-n", namespace, "get", kind, "-o", "json",
                               f"--request-timeout={WORKLOAD_REQUEST_SECONDS}s", timeout=WORKLOAD_COMMAND_SECONDS))["items"]


def _running_pods(kubeconfig: str, namespace: str, *, except_pod: str = "", statefulset: dict | None = None) -> list[str]:
    blockers = []
    image_repository = None
    for pod in _list_workloads(kubeconfig, namespace, "pods"):
        name = pod["metadata"]["name"]
        if name == except_pod or pod["status"].get("phase") in FINISHED_PHASES:
            continue
        if _verifier_label(pod):
            if image_repository is None:
                sts = statefulset if statefulset is not None else _get(kubeconfig, "statefulset", "cell", namespace)
                image_repository = runtime_of(sts)[0].rpartition("@")[0]
            if _verifier_pod(pod, image_repository):
                continue
        blockers.append(name)
    return blockers


def print_running_pods(kubeconfig: str, cell_id: str, except_pod: str) -> None:
    if not CELL_ID_RE.fullmatch(cell_id):
        raise ValueError("not a cell ID")
    if except_pod and not POD_NAME_RE.fullmatch(except_pod):
        raise ValueError("not a pod name")
    for name in _running_pods(kubeconfig, _check_cell_namespace(kubeconfig, cell_id), except_pod=except_pod):
        print(name)


def check_idle(kubeconfig: str, cell_id: str) -> None:
    if not CELL_ID_RE.fullmatch(cell_id):
        raise ValueError("not a cell ID")
    source = _check_cell_namespace(kubeconfig, cell_id)
    statefulset = _get(kubeconfig, "statefulset", "cell", source)
    annotations = statefulset["metadata"].get("annotations") or {}
    if HOLD_ANNOTATION in annotations:
        raise ValueError(f"the cell carries a {annotations[HOLD_ANNOTATION]} hold")
    verifiers = {}
    image_repository = None
    for job in _list_workloads(kubeconfig, source, "jobs"):
        if not job.get("status", {}).get("active"):
            continue
        metadata = job["metadata"]
        template = job["spec"]["template"] if _verifier_label(job) else None
        if (not template or not metadata.get("uid") or not RESTIC_VERIFICATION_JOB_NAME_RE.fullmatch(metadata["name"])
                or not any(owner.get("apiVersion") == "apps/v1" and owner.get("kind") == "StatefulSet"
                           and owner.get("name") == "cell" and owner.get("uid") == statefulset["metadata"]["uid"]
                           for owner in metadata.get("ownerReferences") or [])
                or not _verifier_label(template)):
            raise ValueError("a Job is running in the cell namespace")
        if image_repository is None:
            image_repository = runtime_of(statefulset)[0].rpartition("@")[0]
        if not _verifier_spec(template["spec"], image_repository):
            raise ValueError("a Job is running in the cell namespace")
        verifiers[metadata["uid"]] = metadata["name"]
    if verifiers and image_repository is not None:  # the first admitted verifier Job set the repository
        for pod in _list_workloads(kubeconfig, source, "pods"):
            owners = pod["metadata"].get("ownerReferences") or []
            if (any(uid in verifiers and _job_owner(owner, verifiers[uid], uid)
                    for owner in owners if (uid := owner.get("uid")))
                    and not _verifier_pod(pod, image_repository)):
                raise ValueError("a Job is running in the cell namespace")


def check_outside_backup_window(kubeconfig: str) -> None:
    start, end = backup_window_of(_cellctl(kubeconfig))
    if within_backup_window(dt.datetime.now(dt.UTC).hour, (start, end)):
        raise ValueError(f"inside cellctl's backup window, {start:02d}:00-{end:02d}:00 UTC")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("scratch", "in-place", "helper-pod", "original-offer-job", "idle", "running-pods",
                 "outside-backup-window"):
        command = commands.add_parser(name)
        command.add_argument("--kubeconfig", required=True)
        if name == "outside-backup-window":
            continue
        command.add_argument("--cell-id", required=True)
        if name in ("scratch", "in-place"):
            command.add_argument("--snapshot", required=True)
        if name in ("scratch", "in-place", "helper-pod", "original-offer-job"):
            command.add_argument("--field-manager", required=True)
        if name == "running-pods":
            command.add_argument("--except-pod", default="")
        if name == "scratch":
            command.add_argument("--scratch", required=True)
        if name == "helper-pod":
            command.add_argument("--name", required=True)
            command.add_argument("--scratch")
    commands.add_parser("backup-paths", help="print what a restore rewrites, one line, space-separated")
    commands.add_parser("exclude-patterns", help="print what a backup excludes, one pattern per line")
    commands.add_parser("restore-job-selector", help="print the label selector of cellctl's restore Jobs")
    preview = commands.add_parser(
        "preview",
        help="verify the operator-selected backup and its target binding",
        description="Set RESTIC_REPOSITORY and use the selected cell's existing backup credentials before previewing.",
    )
    preview.add_argument("--kubeconfig", required=True)
    preview.add_argument("--cell-id", required=True)
    preview.add_argument("--snapshot", required=True)
    preview.add_argument("--backup-endpoint", required=True)
    preview.add_argument("--backup-bucket", required=True)
    preview.add_argument("--repository-generation", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "scratch":
            apply_scratch(args.kubeconfig, args.cell_id, args.snapshot, args.scratch, args.field_manager)
        elif args.command == "in-place":
            apply_in_place(args.kubeconfig, args.cell_id, args.snapshot, args.field_manager)
        elif args.command == "preview":
            print(json.dumps(restore_preview(
                args.kubeconfig, args.cell_id, args.snapshot, args.backup_endpoint, args.backup_bucket,
                args.repository_generation,
            )))
        elif args.command == "original-offer-job":
            apply_original_offer(args.kubeconfig, args.cell_id, args.field_manager)
        elif args.command == "helper-pod":
            apply_helper_pod(args.kubeconfig, args.cell_id, args.name, args.field_manager, args.scratch)
        elif args.command == "idle":
            check_idle(args.kubeconfig, args.cell_id)
        elif args.command == "running-pods":
            print_running_pods(args.kubeconfig, args.cell_id, args.except_pod)
        elif args.command == "outside-backup-window":
            check_outside_backup_window(args.kubeconfig)
        elif args.command == "restore-job-selector":
            print(f"{JOB_KIND_LABEL}={JOB_KIND_RESTORE}")
        elif args.command == "exclude-patterns":
            for pattern in STATE_BACKUP_EXCLUDES:
                print(pattern)
        else:
            print(" ".join(BACKUP_PATHS))
    except (ValueError, RuntimeError, KeyError) as error:
        print(f"{args.command}: {error}; stop", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
