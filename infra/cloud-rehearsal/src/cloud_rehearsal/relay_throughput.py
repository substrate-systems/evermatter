"""The reporting-only protected-export relay measurement.

The measurement uses the executor's real authenticated `range` route from one
pack-shaped Pod. It does not gate the rehearsal: poor throughput, a partial
read or a measurement failure is evidence in the report, never a verdict.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import secrets
import string
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from cellctl.manifests import _pod_security_fields, namespace_name
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from . import build, platform, substrate, tls
from .infra import STAGING_BUCKET
from .report import StepFailure

if TYPE_CHECKING:
    from .scenarios import Context

EXECUTOR_NAMESPACE = "exomem-protected-executor"
EXECUTOR_NAME = "exomem-protected-executor"
EXECUTOR_SERVICE = f"{EXECUTOR_NAME}.{EXECUTOR_NAMESPACE}.svc"
EXECUTOR_BASE_URL = f"https://{EXECUTOR_SERVICE}:8770"
EXPORT_URL = EXECUTOR_BASE_URL + "/internal/v1/export"
WORKER_ACCOUNT = "exomem-export-worker"
BLOCK_BYTES = 8 * 1024 * 1024
DEFAULT_ARCHIVE_BYTES = 64 * 1024 * 1024
DEFAULT_DEADLINE_SECONDS = 120.0
MARKER = "RELAY_MEASUREMENT "

MEASUREMENT_SCRIPT = r'''import json, math, os, sys, time
import httpx
export_id = os.environ["MEASUREMENT_EXPORT_ID"]
url = os.environ["MEASUREMENT_EXECUTOR_URL"] + "/range"
archive_bytes = int(os.environ["MEASUREMENT_ARCHIVE_BYTES"])
block = int(os.environ["MEASUREMENT_BLOCK_BYTES"])
deadline = float(os.environ["MEASUREMENT_DEADLINE_SECONDS"])
token = open("/run/exomem/export-authority/token", encoding="ascii").read().strip()
started = time.monotonic()
relayed = 0
ranges = 0
error = None
completed = False
try:
    with httpx.Client(verify="/run/exomem/export-authority/ca.pem", timeout=20.0) as client:
        while relayed < archive_bytes and time.monotonic() - started < deadline:
            length = min(block, archive_bytes - relayed)
            response = client.post(url, json={"export_id": export_id, "offset": relayed, "length": length},
                                   headers={"authorization": "Bearer " + token})
            if response.status_code != 200:
                error = f"range answered {response.status_code}: {response.text[:200]}"
                break
            body = response.content
            if len(body) != length or response.headers.get("x-export-offset") != str(relayed):
                error = "the relay returned a range that did not bind the requested offset and length"
                break
            relayed += len(body)
            ranges += 1
        else:
            completed = relayed == archive_bytes
except Exception as exc:
    error = type(exc).__name__ + ": " + str(exc)[:300]
seconds = max(time.monotonic() - started, 0.000001)
rate = relayed / seconds
largest = math.floor(rate * deadline / block) * block if relayed else 0
print("RELAY_MEASUREMENT " + json.dumps({
    "archive_bytes": archive_bytes, "relayed_bytes": relayed, "completed": completed,
    "seconds": round(seconds, 3), "throughput_bytes_per_second": round(rate, 1),
    "throughput_mib_per_second": round(rate / 1048576, 3), "ranges": ranges,
    "range_block_bytes": block, "deadline_seconds": deadline,
    "largest_archive_bytes_at_deadline": int(largest),
    "largest_archive_mib_at_deadline": round(largest / 1048576, 1), "error": error,
}, sort_keys=True))
sys.exit(0 if completed and error is None else 2)
'''
# The script's arithmetic is intentionally duplicated in the harness: the
# harness calculation is the report's value, the pod's line is evidence of the read.


def largest_archive_at_deadline(relayed_bytes: int, seconds: float, deadline_seconds: float,
                                block_bytes: int = BLOCK_BYTES) -> int:
    """The largest whole-8MiB archive the measured relay rate projects into the deadline."""
    if relayed_bytes <= 0 or seconds <= 0 or deadline_seconds <= 0:
        return 0
    return int(math.floor((relayed_bytes / seconds) * deadline_seconds / block_bytes) * block_bytes)


def record_measurement(evidence: dict[str, Any], measured: dict[str, Any], deadline_seconds: float) -> None:
    """Fold the pod's line into the report evidence. `failed` is a line that carries an error or shows no byte
    relayed: no rate was measured then, and a rate of 0 would read as a slow relay. `partial` is a clean read
    that met the deadline before the archive. A failed read keeps what the pod read (bytes, seconds, ranges,
    error) and drops the rate and projection, so no number in the report passes for a measurement."""
    evidence.update(measured)
    if measured.get("error") or not int(measured.get("relayed_bytes") or 0):
        evidence["status"] = "failed"
        for key in ("throughput_bytes_per_second", "throughput_mib_per_second",
                    "largest_archive_bytes_at_deadline", "largest_archive_mib_at_deadline"):
            evidence.pop(key, None)
        return
    evidence["status"] = "measured" if measured.get("completed") else "partial"
    evidence["largest_archive_bytes_at_deadline"] = largest_archive_at_deadline(
        int(measured["relayed_bytes"]), float(measured.get("seconds") or 0), deadline_seconds)
    evidence["largest_archive_mib_at_deadline"] = round(evidence["largest_archive_bytes_at_deadline"] / 1048576, 1)


def report_line(evidence: dict[str, Any]) -> str:
    if evidence["status"] in ("measured", "partial"):
        return ("[rehearsal] relay throughput: "
                f"{evidence['throughput_mib_per_second']} MiB/s, largest at deadline "
                f"{evidence['largest_archive_mib_at_deadline']} MiB ({evidence['status']}; reporting only)")
    reason = evidence.get("error") or ("no byte was relayed" if evidence["status"] == "failed" else evidence["status"])
    return f"[rehearsal] relay throughput: not measured ({reason})"


def parse_measurement_log(log: str) -> dict[str, Any] | None:
    for line in reversed(log.splitlines()):
        if line.startswith(MARKER):
            try:
                return json.loads(line[len(MARKER):])
            except json.JSONDecodeError:
                return None
    return None


def _public_key() -> str:
    key = ed25519.Ed25519PrivateKey.generate().public_key()
    return key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")


def _apply(ctx: Context, documents: list[dict[str, Any]]) -> None:
    if documents:
        payload = "\n---\n".join(json.dumps(document) for document in documents)
        ctx.kubectl("apply", "--server-side", "--field-manager=rehearsal-relay-measurement", "--filename=-", input_text=payload)


def _secret(namespace: str, name: str, data: dict[str, str], *, secret_type: str = "Opaque") -> dict[str, Any]:
    return {"apiVersion": "v1", "kind": "Secret", "type": secret_type,
            "metadata": {"name": name, "namespace": namespace},
            "data": {key: base64.b64encode(value.encode()).decode() for key, value in data.items()}}


def executor_values(ctx: Context, image: str) -> dict[str, Any]:
    """The relay executor's values, built on the same complete tree the platform rehearsal renders."""
    values = platform.chart_values(
        ctx.stack,
        platform.PlatformConfig(
            cellctl_image=ctx.images.cellctl,
            gateway_image=ctx.images.gateway,
            cell_repository=build.CELL_REPOSITORY,
            backup_window="2-5",
            public_base_url=substrate.PUBLIC_BASE_URL,
            mcp_path=substrate.MCP_PATH,
            trusted_ingress_source_value=ctx.substrate.secrets.ingress_source_value,
        ),
    )
    values["cert-manager"]["enabled"] = True
    values["edge"] = {"apiServerCidrs": [f"{ctx.stack.k3s.ip}/32"]}
    # Closed cell operations exist only where the gateway signs proofs; the executor render carries
    # the same platform posture even though the gateway template itself is not applied here.
    values["cloudGateway"]["artifactTransportEnabled"] = True
    # Artifact transport is part of the same closed signing posture. These objects are not applied
    # with the executor, but the full chart validates their cross-template consistency.
    values["artifactBroker"] = values.get("artifactBroker", {}) | {
        "enabled": True,
        "image": "ghcr.io/substrate-systems/evermatter@sha256:" + "a" * 64,
        "endpoint": "http://10.43.0.25:8767", "cellIds": ["aaaaaaaaaaaaaaaa"],
    }
    values["cells"]["jobEgressExcept"] = [
        *platform.CHART_JOB_EGRESS_EXCEPT, platform.K3S_POD_CIDR, platform.K3S_SERVICE_CIDR,
    ]
    values["operatorDeploy"] = values.get("operatorDeploy", {}) | {
        # Closed pod templates require the release-verification posture even though this render applies
        # only the executor template. The values are the rehearsal's, not a second copy of the chart tree.
        "enabled": True, "sourceRepository": "substrate-systems/evermatter",
        "registryReadSecretName": "registry-read", "minimumRelease": "1.2.3",
    }
    values["cellOperations"] = values.get("cellOperations", {}) | {
        "enforcePodTemplates": True, "allowProtectedExports": True,
        "grantPublicKeys": [_public_key()], "proofPublicKeys": [_public_key()],
    }
    values["protectedExecutor"] = {
        "enabled": True, "image": image, "namespace": EXECUTOR_NAMESPACE,
        "substrateOrigin": substrate.PUBLIC_BASE_URL,
        "substrateEgressCidrs": [],
        # The chart's public-HTTPS egress excludes private ranges. The rehearsal's object-storage
        # double is private, so admit only its own address, as a private staging dependency.
        "stagingEgressCidrs": [f"{ctx.stack.object_store.ip}/32"],
    }
    return values


def install_executor(ctx: Context, image: str) -> str:
    """Install the chart-rendered executor, with cert-manager's two certificates replaced by rehearsal PKI."""
    values = executor_values(ctx, image)
    rendered = platform.render_chart(
        ctx.stack, values, show_only=("templates/protected-executor.yaml",), dependencies=True,
    )
    excluded = {"Issuer", "Certificate", "PrometheusRule"}
    documents = [doc for _, doc in rendered if doc["kind"] not in excluded]
    pki = tls.make_pki(ctx.stack.workdir / "executor-tls", (EXECUTOR_SERVICE,))
    leaf = pki.leaves[EXECUTOR_SERVICE]
    ca_pem = pki.ca_path.read_text(encoding="utf-8")
    documents.extend([
        _secret(EXECUTOR_NAMESPACE, f"{EXECUTOR_NAME}-serving", {"tls.crt": leaf.cert_pem, "tls.key": leaf.key_pem},
                secret_type="kubernetes.io/tls"),
        _secret(EXECUTOR_NAMESPACE, "exomem-executor-database-dsn", {
            "dsn": ctx.stack.postgres.dsn("exomem_executor", from_host=False)}),
        _secret(EXECUTOR_NAMESPACE, "exomem-restore-executor-secret", {"secret": secrets.token_urlsafe(32)}),
        _secret(EXECUTOR_NAMESPACE, "exomem-executor-staging-secret", {
            "keyId": ctx.stack.object_store.access_key, "applicationKey": ctx.stack.object_store.secret_key}),
    ])
    _apply(ctx, documents)
    ctx.kubectl("rollout", "status", f"deployment/{EXECUTOR_NAME}", "--namespace", EXECUTOR_NAMESPACE, "--timeout=240s")
    ctx.report.overlays.append(
        "protected executor measurement: cert-manager's issuer and leaf are replaced by the rehearsal CA; "
        "the executor workload, service, RBAC, network policy and 500m/384Mi limits render from the platform chart, "
        "with private HTTPS egress admitted only to the rehearsal object store's /32")
    return ca_pem


def measurement_pod(namespace: str, pod_name: str, image: str, export_id: str, archive_bytes: int,
                    deadline_seconds: float) -> dict[str, Any]:
    env = [
        {"name": "MEASUREMENT_EXPORT_ID", "value": export_id},
        {"name": "MEASUREMENT_EXECUTOR_URL", "value": EXPORT_URL},
        {"name": "MEASUREMENT_ARCHIVE_BYTES", "value": str(archive_bytes)},
        {"name": "MEASUREMENT_BLOCK_BYTES", "value": str(BLOCK_BYTES)},
        {"name": "MEASUREMENT_DEADLINE_SECONDS", "value": str(deadline_seconds)},
    ]
    return {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": pod_name, "namespace": namespace,
                     "labels": {"exomem.io/relay-measurement": export_id, "exomem.io/cell-job": "export-pack"}},
        "spec": {
            "restartPolicy": "Never", "serviceAccountName": WORKER_ACCOUNT,
            # cellctl's own pack Pod fields, not a copy: the measurement stays pack-shaped by construction. A copy
            # that dropped fsGroup left the root-owned 0440 export-authority files unreadable to the runtime user.
            **_pod_security_fields(),
            "containers": [{
                "name": "export-pack", "image": image, "imagePullPolicy": "IfNotPresent",
                "command": ["python", "/measurement/relay.py"], "env": env,
                "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "500m", "memory": "256Mi"}},
                "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                     "capabilities": {"drop": ["ALL"]}},
                "volumeMounts": [
                    {"name": "measurement", "mountPath": "/measurement", "readOnly": True},
                    {"name": "export-authority", "mountPath": "/run/exomem/export-authority", "readOnly": True},
                    {"name": "tmp", "mountPath": "/tmp"},
                ],
            }],
            "volumes": [
                {"name": "measurement", "configMap": {"name": f"relay-measurement-{export_id[:8]}", "defaultMode": 0o444}},
                {"name": "export-authority", "projected": {"defaultMode": 0o440, "sources": [
                    {"serviceAccountToken": {"audience": EXPORT_URL, "expirationSeconds": 1800, "path": "token"}},
                    {"configMap": {"name": "exomem-protected-executor-ca", "items": [{"key": "ca.pem", "path": "ca.pem"}]}},
                ]}},
                {"name": "tmp", "emptyDir": {"sizeLimit": "16Mi"}},
            ],
        },
    }


# The seeded request and attempt stay open for this long: far past the measurement's own deadline.
ATTEMPT_WINDOW = timedelta(hours=1)


def seeded_export(*, export_id: uuid.UUID, cell_id: str, archive_bytes: int, digest: str,
                  now: datetime) -> dict[str, Any]:
    """The export row the measurement seeds, as the columns it sets.

    It is `ready`, not left unobserved: this rehearsal's cellctl serves no protected exports, so it fails a
    protected row it finds unobserved (exports.decide_export, PROTECTED_EXPORTS_DISABLED). The executor then
    answers every call 409 EXPORT_ATTEMPT_ENDED, because a failed export is no longer wanted
    (cloud_export_executor._wanted, _open_attempt). A `ready` row is one cellctl leaves alone until its
    `expires_at` (exports.settle_step), and the executor still wants it while its attempt is unpublished."""
    return {
        "export_id": export_id, "cell_id": cell_id, "recipient": "age1" + "q" * 58,
        "operation_grant": "rehearsal-measurement-grant", "observed_state": "ready",
        "archive_bytes": archive_bytes, "archive_sha256": digest, "ready_at": now, "expires_at": now + ATTEMPT_WINDOW,
    }


async def seed_attempt(ctx: Context, *, cell_id: str, export_id: uuid.UUID, pod_uid: str, version_id: str,
                       archive_bytes: int, digest: str) -> None:
    binding_id = uuid.uuid4()
    now = datetime.now(UTC)
    export = seeded_export(export_id=export_id, cell_id=cell_id, archive_bytes=archive_bytes, digest=digest, now=now)
    await ctx.execute(
        "UPDATE exomem_cloud_cells SET encrypted_exports_enrolled_at = COALESCE(encrypted_exports_enrolled_at, now())"
        " WHERE cell_id = $1", cell_id)
    # The column names are this module's own constants, never a request's value.
    await ctx.execute(
        f"INSERT INTO exomem_cloud_exports({', '.join(export)})"
        f" VALUES({', '.join(f'${number}' for number in range(1, len(export) + 1))})", *export.values())
    await ctx.execute(
        "INSERT INTO exomem_cloud_storage_bindings(storage_binding_id,cell_id,provider,csi_volume_handle,"
        " namespace_uid,claim_uid,volume_uid) VALUES($1,$2,'hetzner',$3,$4,$5,$6)",
        binding_id, cell_id, "1", uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    await ctx.execute(
        "INSERT INTO exomem_cloud_export_attempts(export_id,cell_id,source_binding_id,authority_until,"
        " pause_pod_uid,captured_at,upload_id,pack_pod_uid,sealed_bytes,sealed_sha256,sealed_parts,version_id,completed_at)"
        " VALUES($1,$2,$3,$4,$5,now(),$6,$7,$8,$9,$10,$11,now())",
        export_id, cell_id, binding_id, now + ATTEMPT_WINDOW, uuid.uuid4(), "measurement-upload",
        uuid.UUID(pod_uid), archive_bytes, digest, max(1, math.ceil(archive_bytes / BLOCK_BYTES)), version_id)


async def run_measurement(ctx: Context, image: str, *, archive_bytes: int = DEFAULT_ARCHIVE_BYTES,
                          deadline_seconds: float = DEFAULT_DEADLINE_SECONDS) -> dict[str, Any]:
    if not ctx.a.cell_id:
        raise StepFailure("the relay measurement needs the provisioned synthetic owner")
    cell_id = ctx.a.cell_id
    namespace = namespace_name(cell_id)
    export_id = uuid.uuid4()
    suffix = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(5))
    pod_name = f"export-{export_id.hex}-pack-{suffix}"
    evidence: dict[str, Any] = {
        "measurement_shape": "one pack-shaped Pod reading sequential 8 MiB ranges through the executor range route",
        "executor_resources": {"requests": {"cpu": "50m", "memory": "128Mi"}, "limits": {"cpu": "500m", "memory": "384Mi"}},
        "archive_bytes": archive_bytes, "archive_mib": round(archive_bytes / 1048576, 1),
        "deadline_seconds": deadline_seconds, "range_block_bytes": BLOCK_BYTES,
        "gating": False, "export_id": str(export_id), "status": "setup",
    }
    try:
        archive = hashlib.sha256()
        # A deterministic, low-compression byte stream: enough to make storage work real without keeping it on disk.
        key = f"exports/{cell_id}/{export_id}.age"
        chunks = []
        remaining = archive_bytes
        counter = 0
        while remaining:
            size = min(1024 * 1024, remaining)
            chunk = hashlib.shake_256(f"relay-measurement-{counter}".encode()).digest(size)
            archive.update(chunk)
            chunks.append(chunk)
            remaining -= size
            counter += 1
        body = b"".join(chunks)
        archive.update(b"")
        response = ctx.s3().put_object(Bucket=STAGING_BUCKET, Key=key, Body=body)
        version_id = response.get("VersionId", "null")
        evidence["object_key"] = key
        evidence["object_version_present"] = version_id != "null"
        ca_pem = install_executor(ctx, image)
        config = {
            "apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": f"relay-measurement-{str(export_id)[:8]}", "namespace": namespace},
            "data": {"relay.py": MEASUREMENT_SCRIPT},
        }
        ca_config = {"apiVersion": "v1", "kind": "ConfigMap",
                     "metadata": {"name": "exomem-protected-executor-ca", "namespace": namespace},
                     "data": {"ca.pem": ca_pem}}
        account = {"apiVersion": "v1", "kind": "ServiceAccount", "automountServiceAccountToken": False,
                   "metadata": {"name": WORKER_ACCOUNT, "namespace": namespace}}
        egress = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
                  "metadata": {"name": "relay-measurement-egress", "namespace": namespace},
                  "spec": {"podSelector": {"matchLabels": {"exomem.io/relay-measurement": str(export_id)}},
                           "policyTypes": ["Egress"], "egress": [{}]}}
        pod = measurement_pod(namespace, pod_name, ctx.images.cell_v1, str(export_id), archive_bytes, deadline_seconds)
        _apply(ctx, [config, ca_config, account, egress])
        created = json.loads(ctx.kubectl("create", "--filename=-", "--output=json", input_text=json.dumps(pod)).stdout)
        pod_uid = created["metadata"]["uid"]
        await seed_attempt(ctx, cell_id=cell_id, export_id=export_id, pod_uid=pod_uid,
                           version_id=version_id, archive_bytes=len(body), digest=archive.hexdigest())
        started = time.monotonic()
        while time.monotonic() - started < deadline_seconds + 90:
            state = ctx.kube_json("get", "pod", pod_name, "--namespace", namespace)
            if state["status"].get("phase") in ("Succeeded", "Failed"):
                break
            await asyncio.sleep(2)
        else:
            evidence["status"] = "pod_deadline_exceeded"
        log = ctx.kubectl("logs", pod_name, "--namespace", namespace, check=False).stdout
        measured = parse_measurement_log(log)
        if measured is None:
            evidence.update({"status": "no_measurement_line", "pod_log_tail": log[-1200:]})
        else:
            record_measurement(evidence, measured, deadline_seconds)
        evidence["harness_seconds"] = round(time.monotonic() - started, 2)
        print(report_line(evidence), flush=True)
        return evidence
    finally:
        ctx.report.stages.setdefault("relay_throughput", {})["evidence"] = evidence
