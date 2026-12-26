"""Task 3.10: cellctl against a real, disposable K3s cluster.

Everything before this file exercises manifests.py/decide.py/reconcile.py
against in-memory fakes (test_reconcile.py) or a disposable Postgres alone
(test_db.py, test_fixture_schema.py). This file is the one place lane B
proves the imperative shell (k8s_client.py) actually talks to a real
Kubernetes API server the way the design assumes: real RBAC (as the actual
`cellctl` ServiceAccount, not cluster-admin), a real ValidatingAdmissionPolicy,
a real StatefulSet/PVC controller, real pod lifecycle, a real S3-compatible
backup/restore round trip, and real NetworkPolicy enforcement.

Skipped by default (like tests/test_hosted_k3s_admission.py's pattern in the
repository root): set RUN_CELLCTL_K3S_TEST=1 and have Docker + a `helm`
binary (HELM_BIN, or `helm` on PATH) available.

Deliberate stand-ins, each named where it matters below and in the delivery
report:

- Cell image: backup/restore scenarios use a minimal stand-in (serves
  /health, /health/ready, and test-only /write and
  /read endpoints round-tripping an owner-only file under the vault and
  under /data/host) is built and imported into the cluster, plus a second,
  deliberately-never-ready variant used only to force a canary failure. It
  implements no MCP protocol. The protected-import case uses a supplied,
  source-built Cloud image for the runtime and every Job, with only the
  disposable storage CA added to its certificate bundle.
- Object storage: a real MinIO container (Chainguard's build) stands in for
  B2's S3-compatible endpoint per the D8 amendment, so the backup/restore
  Jobs' restic calls are genuinely live. MinIO's one root credential plays
  cellctl's staging key and, in the cell's `cell-object-store-key` Secret
  (written under the real key custodian service account, not by cellctl),
  the cell's backup key -- MinIO plays the network protocol, not B2's
  per-key security model. The custodian's own B2 key calls are covered by
  infra/key-custodian/tests/test_custodian.py; cellctl's one B2 call, the
  locked bucket's listing, is not made here.
- Hetzner volumes: the already-tested in-process FakeHetznerVolumeProvider
  (no real Hetzner account is ever contacted).
- StorageClass: the platform chart's rendered `exomem-cloud-encrypted`
  StorageClass targets `csi.hetzner.cloud`, unusable here. A same-named
  StorageClass backed by k3s's built-in local-path provisioner is created
  instead, so real PVC binding still exercises the actual manifest (the
  PVC's `storageClassName` is unchanged) without a real cloud volume. One
  consequence: local-path PVs carry no `spec.csi` block, so
  `k8s_client.py`'s `pvc_volume_id` (read from `pv.spec.csi.volume_handle`)
  never populates -- a known, narrow gap in this stand-in's coverage, not a
  code defect (see the delivery report).
- Protected executor: the last test in this file runs the executor from the
  platform chart. Its stand-ins for Substrate, the control database, the volume
  and the restore-execution slice are named in the comment above that test.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import copy
import hashlib
import io
import ipaddress
import json
import os
import random
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import tarfile
import time
import uuid
import zipfile
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

import asyncpg
import boto3
import jwt
import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from evermatter.cloud_binding_store import StorageBindingJournal
from evermatter.cloud_executor_db import executor_pool
from evermatter.cloud_executor_service import METRICS_PORT
from evermatter.cloud_export_protocol import EXPORT_PATH
from evermatter.cloud_grant import GRANT_AUDIENCE, GRANT_PUBLIC_KEY_ENV
from evermatter.cloud_import_registration import REGISTRATION_PATH, SERVING_SERVICE_ACCOUNT
from evermatter.cloud_restore_permission import (
    _CREDENTIAL_PATH as RESTORE_CREDENTIAL_DIR,
)
from evermatter.cloud_restore_permission import (
    RESTORE_EXECUTOR_URL_ENV,
    RESTORE_PERMISSION_PATH,
    RESTORE_POD_UID_ENV,
)
from evermatter.cloud_restore_worker import (
    WORKER_CONTAINER,
    WORKER_MOUNT_PATH,
    WORKER_SERVICE_ACCOUNT,
    worker_pod_name,
)
from evermatter.cloud_storage_binding import VolumeIdentity
from evermatter.cloud_writer_fence import WriterFence, WriterFenceJournal
from kubernetes import client as k8s
from kubernetes import config as k8s_config
from kubernetes.client.exceptions import ApiException
from prometheus_client.parser import text_string_to_metric_families

from cellctl.capacity import CapacityConfig
from cellctl.decide import ReconcileConfig
from cellctl.export_layout import ARCHIVE_BOUND, staging_claim_name
from cellctl.export_layout import job_name as export_job_name
from cellctl.exports import PACK, PAUSE, TRANSFER, UPLOAD, VERIFY, ExportRow, export_size
from cellctl.imports import PHASES, job_name
from cellctl.k8s_client import ClusterClient
from cellctl.manifests import (
    BACKUP_JOB_NAME,
    EXPORT_WORKER_ACCOUNT,
    IMPORT_EXECUTOR_CA_CONFIGMAP,
    IMPORT_EXECUTOR_NAME,
    IMPORT_EXECUTOR_PORT,
    JOB_IMAGE_CHECK_LABEL,
    JOB_KIND_BACKUP,
    JOB_KIND_LABEL,
    JOB_KIND_PREPARE,
    JOB_KIND_RESTIC_VERIFY,
    JOB_KIND_RESTORE,
    OBJECT_STORE_KEY_ID_FIELD,
    OBJECT_STORE_KEY_SECRET,
    OBJECT_STORE_KEY_SECRET_FIELD,
    PROTECTED_EXPORTS_LABEL,
    RESTIC_VERIFICATION_ANNOTATION,
    ROW_GENERATION_ANNOTATION,
    UPGRADE_WINDOW_ANNOTATION,
    UPGRADE_WINDOW_AT_ANNOTATION,
    CellManifestSpec,
    hold_job_name,
    namespace_name,
    render_export_job,
    render_prepare_job,
)
from cellctl.reconcile import ClusterConfig, SecretsConfig, _is_refusal, reconcile_once
from cellctl.state import (
    CANARY_EXPORTING,
    NODE_CORE_CONTROLLED,
    NODE_CORE_LABEL,
    NODE_SWAP_ACTIVE,
    NODE_SWAP_LABEL,
    ClusterObservation,
)
from cellctl.storage.fake_hetzner import FakeHetznerVolumeProvider
from cellctl.upgrade_window import DEFAULT, Window, WindowConfig

from .conftest import CellDatabase, PostgresServer, _bootstrap_roles, _create_cell_db, _wait_ready
from .test_key_custodian_chart import CUSTODIAN

CELLCTL_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = CELLCTL_ROOT.parents[1]
PLATFORM_CHART = REPO_ROOT / "infra/helm/platform"
IMAGE_DIR = CELLCTL_ROOT / "tests" / "_k3s_standin_image"
BROKEN_IMAGE_DIR = CELLCTL_ROOT / "tests" / "_k3s_standin_image_broken"
K3S_GATE = REPO_ROOT / "infra/contracts/exomem-hosted-runtime-k3s-gate-v1.json"
AUDIT_POLICY = REPO_ROOT / "infra/ansible/roles/k3s/files/audit-policy.yaml"
# The signing cap that the inventory gives the controller manager in the backend window (the `k3s` role's
# k3s_cluster_signing_duration, empty by default so that no other run restarts the server). The disposable
# K3s starts with it, as a node with the cap does.
SIGNING_CAP = "1h"
K3S_AUDIT_LOG = "/var/lib/rancher/k3s/server/logs/audit.log"

RUN_LIVE = os.environ.get("RUN_CELLCTL_K3S_TEST") == "1"
HELM = os.environ.get("HELM_BIN") or shutil.which("helm")
K3S_IMAGE = json.loads(K3S_GATE.read_text(encoding="utf-8"))["k3sImage"]
STANDIN_REPOSITORY = "cellctl-standin.test/exomem-cell"


def _cell_repositories(repository: str, extra: list[dict[str, str]] | None = None) -> str:
    """The `--set-json` value that admits the stand-in repository and any extra attested pairs."""
    repositories = [{"repository": repository, "builder": "example/standin"}, *(extra or [])]
    return "cellctl.cellImageRepositories=" + json.dumps(repositories)
NAMESPACE_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"
# MinIO's own community images (quay.io/minio/minio, minio/minio) are no
# longer pullable; Chainguard's digest-pinned build stands in. It runs as
# root here on a named volume: the image's non-root user cannot write the
# container's /data, and MinIO refuses the overlay root filesystem ("Rename
# across devices"). The volume also keeps the bucket across the outage
# scenario's docker stop/start.
MINIO_IMAGE = "chainguard/minio@sha256:bd014394a80898e68c149f2311fdf8d5a2c2f3bb2c33b9327ae6d02b4b065ae1"
MINIO_ACCESS_KEY = "cellctltest"
MINIO_SECRET_KEY = "cellctltestsecret1"
BUCKET_NAME = "exomem-cloud-backups"
# The identity the platform chart gives the key custodian (templates/key-custodian.yaml).
CUSTODIAN_USERNAME = "system:serviceaccount:exomem-key-custody:key-custodian"

# Short but real deadlines so the live test exercises the actual D6/D8 timeout
# branches without waiting on the 30/15-minute readiness and backup production defaults.
LIVE_CONFIG = ReconcileConfig(
    init_deadline=timedelta(seconds=90),
    # The StatefulSet's terminationGracePeriodSeconds is 30s, and the real
    # restic round trip against MinIO (repo init/snapshots + backup + forget
    # --prune) still has to fit inside this same deadline after that pod
    # actually terminates, so 60s cut it too close live; 180s leaves real
    # headroom while still exercising the real D8 timeout branch elsewhere.
    backup_deadline=timedelta(seconds=180),
    upgrade_ready_deadline=timedelta(seconds=20),
    # D8's production window is 02:00-05:00 UTC; the live run needs the nightly
    # path to be eligible whenever the suite happens to run.
    backup_window=(0, 24),
)


def _run(
    command: list[str], *, input_text: str | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command, cwd=REPO_ROOT, input=input_text, text=True, capture_output=True, check=False
    )
    if check and result.returncode != 0:
        raise AssertionError(f"{command}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}")
    return result


def _cell_id() -> str:
    return "".join(random.choice(NAMESPACE_ALPHABET) for _ in range(16))


def _build_standin_image(image_dir: Path) -> str:
    tag = f"cellctl-standin/exomem-cell:{uuid.uuid4().hex[:12]}"
    _run(["docker", "build", "--tag", tag, str(image_dir)])
    return tag


def _build_verification_image() -> str:
    """Use the production build stage's checked restic with the small test runtime."""
    fetch_tag = f"cellctl-standin/restic-fetch:{uuid.uuid4().hex[:12]}"
    _run(["docker", "build", "--target", "restic-fetch", "--tag", fetch_tag, str(REPO_ROOT)])
    standin = (IMAGE_DIR / "Dockerfile").read_text(encoding="utf-8")
    standin = standin.replace("RUN apk add --no-cache restic",
                             f"COPY --from={fetch_tag} /usr/local/bin/restic /usr/local/bin/restic")
    tag = f"cellctl-standin/exomem-cell:{uuid.uuid4().hex[:12]}"
    _run(["docker", "build", "--file", "-", "--tag", tag, str(IMAGE_DIR)], input_text=standin)
    _run(["docker", "run", "--rm", "--read-only", tag, "python3", "-c", "from exomem.vault import _is_vault"])
    return tag


def _import_image(k3s_name: str, image: str, *, repository: str) -> str:
    save = subprocess.Popen(["docker", "save", image], cwd=REPO_ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert save.stdout is not None
    imported = subprocess.run(
        ["docker", "exec", "--interactive", k3s_name, "ctr", "images", "import", "-"],
        cwd=REPO_ROOT,
        stdin=save.stdout,
        capture_output=True,
        check=False,
    )
    save.stdout.close()
    save_stderr = b"" if save.stderr is None else save.stderr.read()
    save_returncode = save.wait()
    assert imported.returncode == 0, (imported.stdout + imported.stderr).decode(errors="replace") + save_stderr.decode(errors="replace")
    assert save_returncode == 0, save_stderr.decode(errors="replace")

    images = _run(["docker", "exec", k3s_name, "ctr", "images", "ls"]).stdout
    manifest_digest = None
    for line in images.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 3 and fields[0].endswith(image):
            manifest_digest = fields[2]
            break
    assert manifest_digest is not None, images
    digest_reference = f"{repository}@{manifest_digest}"
    _run(["docker", "exec", k3s_name, "ctr", "images", "tag", f"docker.io/library/{image}", digest_reference], check=False)
    verify = _run(["docker", "exec", k3s_name, "ctr", "images", "ls"]).stdout
    if digest_reference not in verify:
        imported_reference = None
        for line in images.splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 3 and fields[0].endswith(image):
                imported_reference = fields[0]
                break
        assert imported_reference is not None, images
        _run(["docker", "exec", k3s_name, "ctr", "images", "tag", imported_reference, digest_reference])
    return digest_reference


def _kubectl(
    k3s_name: str, args: list[str], *, documents: list[dict[str, Any]] | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    input_text = None if documents is None else "---\n".join(yaml.safe_dump(doc, sort_keys=False) for doc in documents)
    return _run(["docker", "exec", "--interactive", k3s_name, "kubectl", *args], input_text=input_text, check=check)


def _wait_for(predicate, *, timeout: float, interval: float = 1.0, description: str) -> None:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except Exception as error:  # noqa: BLE001 - retry until timeout, then raise
            last_error = error
        time.sleep(interval)
    detail = f" (last error: {last_error})" if last_error else ""
    raise AssertionError(f"timed out waiting for: {description}{detail}")


def _wait_for_policies_to_type_check(k3s_name: str, *policies: str) -> None:
    """An admission policy enforces once its type check has run without warnings."""
    _wait_for(lambda: all(
        "typeChecking" in (status := json.loads(_kubectl(k3s_name, ["get", "validatingadmissionpolicy",
                          policy, "--output=json"]).stdout).get("status", {}))
        and not status["typeChecking"].get("expressionWarnings")
        for policy in policies),
        timeout=30, description=f"{', '.join(policies)} to type-check")


def _exec_py(k3s_name: str, namespace: str, pod: str, source: str, *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return _kubectl(k3s_name, [*_break_glass(k3s_name, namespace), "exec", "--namespace", namespace, pod, "--", "python3", "-c", source], check=check)


def _print_job_diagnostics(k3s_name: str, namespace: str, job_kind: str) -> None:
    """Dumps a backup/restore Job's status and its pod's logs/termination
    message, for a fast root cause when a hold takes an unexpected branch --
    cheaper than re-running the whole live cluster to find out why."""

    # Job names are per hold (manifests.py hold_job_name), so list every Job
    # of this kind: the current hold's and any earlier one still inside its TTL.
    selector = f"{JOB_KIND_LABEL}={job_kind}"
    job = _kubectl(
        k3s_name,
        ["get", "jobs", "--namespace", namespace, f"--selector={selector}", "--output=json"],
        check=False,
    )
    print(f"[3.10] diagnostics: jobs {selector} status = {job.stdout or job.stderr}")
    logs = _kubectl(
        k3s_name,
        ["logs", "--namespace", namespace, f"--selector={selector}", "--all-containers", "--tail=200"],
        check=False,
    )
    print(f"[3.10] diagnostics: jobs {selector} pod logs =\n{logs.stdout}{logs.stderr}")
    pods = _kubectl(
        k3s_name,
        ["get", "pods", "--namespace", namespace, f"--selector={selector}", "--output=json"],
        check=False,
    )
    print(f"[3.10] diagnostics: jobs {selector} pod statuses = {pods.stdout or pods.stderr}")


@dataclass
class K3sCluster:
    name: str
    kubeconfig: Path
    host: str
    network: str
    minio_name: str
    minio_ip: str
    minio_loopback: str


def _bootstrap_backup_bucket(network: str, minio_ip: str) -> None:
    """Real B2 buckets are provisioned once by ops before any cell exists;
    this MinIO stand-in starts with none. Without this, the backup Job's
    `restic snapshots || restic init` (manifests.py) hits restic 0.17+'s S3
    backend retrying a missing-*bucket* error for minutes on end (found
    live: it fails fast on a missing *repository* in an existing bucket --
    the real first-backup shape -- but not on a missing bucket outright).
    One throwaway `restic init` creates the bucket as a side effect."""

    _run(
        [
            "docker", "run", "--rm", "--network", network,
            "-e", f"AWS_ACCESS_KEY_ID={MINIO_ACCESS_KEY}",
            "-e", f"AWS_SECRET_ACCESS_KEY={MINIO_SECRET_KEY}",
            "-e", "RESTIC_PASSWORD=bucket-bootstrap",
            "python:3.12-alpine", "sh", "-c",
            (
                "apk add --no-cache restic >/dev/null 2>&1 && "
                f"restic -r s3:http://{minio_ip}:443/{BUCKET_NAME}/cells/__bootstrap__ init"
            ),
        ]
    )


@pytest.fixture(scope="module")
def k3s(tmp_path_factory: pytest.TempPathFactory) -> Iterator[K3sCluster]:
    with _disposable_k3s(tmp_path_factory) as cluster:
        yield cluster


@pytest.fixture
def outage_k3s(tmp_path_factory: pytest.TempPathFactory) -> Iterator[K3sCluster]:
    # Keep the dead webhook and its admission bindings out of the platform suite's shared cluster.
    with _disposable_k3s(tmp_path_factory) as cluster:
        yield cluster


@contextmanager
def _disposable_k3s(tmp_path_factory: pytest.TempPathFactory) -> Iterator[K3sCluster]:
    if not RUN_LIVE:
        pytest.skip("set RUN_CELLCTL_K3S_TEST=1 to run the real-cluster 3.10 integration test")
    if HELM is None:
        pytest.skip("set HELM_BIN (or put helm on PATH) to run the 3.10 integration test")
    if shutil.which("docker") is None:
        pytest.skip("Docker is required for the 3.10 integration test")

    suffix = uuid.uuid4().hex[:12]
    # A parallel session's own prefix keeps its containers apart from others'.
    prefix = os.environ.get("CELLCTL_K3S_NAME_PREFIX", "cellctl")
    name = f"{prefix}-k3s-{suffix}"
    network = f"{prefix}-net-{suffix}"
    minio_name = f"{prefix}-minio-{suffix}"
    minio_volume = f"{prefix}-minio-data-{suffix}"
    work = tmp_path_factory.mktemp("cellctl-k3s")

    network_args = ["docker", "network", "create"]
    if subnet := os.environ.get("CELLCTL_K3S_NETWORK_SUBNET"):
        network_args += ["--subnet", subnet]
    _run([*network_args, network])
    try:
        # k3s's embedded NetworkPolicy controller is on by default (D5/D11's
        # production k3s config in infra/ansible/roles/k3s/templates/
        # config.yaml.j2 disables only traefik, servicelb and local-storage,
        # never network-policy), so this container needs nothing extra to
        # match production's enforcement.
        # PodCertificateRequest is beta but off by default in v1.35 (locked
        # on from v1.36): with it off, the API server drops a podCertificate
        # projected source before admission, so NEW-1's denial of one could
        # never reach the ValidatingAdmissionPolicy it is meant to prove. The
        # gate needs certificates.k8s.io/v1beta1 served too, or the API
        # server's own PodCertificateRequest informer keeps it from ready.
        # The node's own audit policy (harden-exomem-cloud-operator-access
        # D7), so the operator-access runbook's audit-log steps are
        # rehearsed against the same policy the node runs.
        _run(
            [
                "docker", "run", "--privileged", "--detach", "--name", name,
                "--network", network,
                "--publish", "127.0.0.1::6443",
                "--mount", f"type=bind,src={AUDIT_POLICY},dst=/etc/rancher/k3s/audit-policy.yaml,readonly",
                K3S_IMAGE, "server",
                "--disable=traefik", "--disable=servicelb",
                "--write-kubeconfig-mode=600",
                f"--kube-controller-manager-arg=cluster-signing-duration={SIGNING_CAP}",
                "--kube-apiserver-arg=feature-gates=PodCertificateRequest=true",
                "--kube-apiserver-arg=runtime-config=certificates.k8s.io/v1beta1=true",
                "--kube-apiserver-arg=audit-policy-file=/etc/rancher/k3s/audit-policy.yaml",
                f"--kube-apiserver-arg=audit-log-path={K3S_AUDIT_LOG}",
            ]
        )
        _run(
            [
                "docker", "run", "--detach", "--name", minio_name,
                "--network", network,
                "--user", "0:0",
                "--publish", "127.0.0.1::443",
                "--mount", f"type=volume,src={minio_volume},dst=/data",
                "-e", f"MINIO_ROOT_USER={MINIO_ACCESS_KEY}",
                "-e", f"MINIO_ROOT_PASSWORD={MINIO_SECRET_KEY}",
                MINIO_IMAGE, "server", "/data", "--address", ":443",
            ]
        )
        try:
            _wait_for(
                lambda: _run(["docker", "exec", name, "kubectl", "get", "--raw=/readyz"], check=False).stdout.strip() == "ok",
                timeout=120, description="k3s API server readiness",
            )
            minio_ip = _run(
                [
                    "docker", "inspect", "-f",
                    "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", minio_name,
                ]
            ).stdout.strip()
            assert minio_ip, "MinIO container has no IP on the shared docker network"
            _bootstrap_backup_bucket(network, minio_ip)

            published = _run(["docker", "port", name, "6443/tcp"]).stdout.strip()
            host_port = published.split(":")[-1]
            minio_loopback = _run(["docker", "port", minio_name, "443/tcp"]).stdout.strip()
            raw_kubeconfig = _run(["docker", "exec", name, "cat", "/etc/rancher/k3s/k3s.yaml"]).stdout
            raw_kubeconfig = raw_kubeconfig.replace("https://127.0.0.1:6443", f"https://127.0.0.1:{host_port}")
            kubeconfig_path = work / "kubeconfig.yaml"
            kubeconfig_path.write_text(raw_kubeconfig, encoding="utf-8")
            kubeconfig_path.chmod(0o600)
            # Helm installs the platform into its release namespace, so it
            # always exists in production; the chart puts namespaced objects
            # there (cellctl's alert-delivery Role and RoleBinding).
            _run(["docker", "exec", name, "kubectl", "create", "namespace", "exomem-platform"])
            # The break-glass role, its admission policies and the connect guard, which every exec probe below meets.
            _kubectl(name, ["apply", "--filename=-"], documents=_render_platform("templates/operator-access.yaml"))
            yield K3sCluster(
                name=name,
                kubeconfig=kubeconfig_path,
                host=f"https://127.0.0.1:{host_port}",
                network=network,
                minio_name=minio_name,
                minio_ip=minio_ip,
                minio_loopback=minio_loopback,
            )
        finally:
            logs = _run(["docker", "logs", name], check=False)
            (work / "k3s.log").write_text(logs.stdout + logs.stderr, encoding="utf-8")
            minio_logs = _run(["docker", "logs", minio_name], check=False)
            (work / "minio.log").write_text(minio_logs.stdout + minio_logs.stderr, encoding="utf-8")
            _run(["docker", "rm", "--force", "--volumes", name], check=False)
            _run(["docker", "rm", "--force", minio_name], check=False)
            _run(["docker", "volume", "rm", "--force", minio_volume], check=False)
    finally:
        _run(["docker", "network", "rm", network], check=False)


def _admin_api_client(k3s: K3sCluster) -> k8s.ApiClient:
    configuration = k8s.Configuration()
    k8s_config.load_kube_config(config_file=str(k3s.kubeconfig), client_configuration=configuration)
    return k8s.ApiClient(configuration)


def _sa_api_client(k3s: K3sCluster, *, token: str) -> k8s.ApiClient:
    configuration = k8s.Configuration()
    configuration.host = k3s.host
    configuration.verify_ssl = False
    return k8s.ApiClient(configuration, header_name="Authorization", header_value=f"Bearer {token}")


def _issue_sa_token(k3s: K3sCluster, *, name: str, namespace: str, duration: str = "60m") -> str:
    return _kubectl(
        k3s.name, ["create", "token", name, "--namespace", namespace, f"--duration={duration}"]
    ).stdout.strip()


def _disposable_tls(address: str, *, name: str) -> tuple[bytes, bytes, bytes]:
    """A one-day CA and a server certificate for one container IP, as PEM: the CA, the leaf and the leaf's PKCS8 key."""
    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"{name} CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                         key_encipherment=False, data_encipherment=False, key_agreement=False,
                         key_cert_sign=True, crl_sign=True, encipher_only=None, decipher_only=None), critical=True)
          .sign(ca_key, hashes.SHA256()))
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
            .issuer_name(ca_name).public_key(leaf_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    return (ca.public_bytes(serialization.Encoding.PEM), leaf.public_bytes(serialization.Encoding.PEM),
            leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                   serialization.NoEncryption()))


def _trusting_image(source_image: str, ca_pem: bytes, tag: str, context: Path) -> None:
    """Build `tag` from `source_image` with one more root CA in its certificate bundle; nothing else changes."""
    context.mkdir(parents=True, exist_ok=True)
    (context / "ca.crt").write_bytes(ca_pem)
    (context / "Dockerfile").write_text(
        f"FROM {source_image}\nUSER 0:0\nCOPY ca.crt /tmp/import-ca.crt\n"
        "RUN cat /tmp/import-ca.crt >> /etc/ssl/certs/ca-certificates.crt && rm /tmp/import-ca.crt\n"
        "USER 10001:10001\n", encoding="utf-8")
    _run(["docker", "build", "--tag", tag, str(context)])


@pytest.fixture
def import_storage(k3s: K3sCluster, tmp_path: Path) -> Iterator[dict[str, Any]]:
    source_image = os.environ.get("CELLCTL_K3S_IMPORT_IMAGE")
    if not source_image:
        pytest.skip("set CELLCTL_K3S_IMPORT_IMAGE to the source-built Cloud image")
    work = tmp_path / "import-storage"
    certificates = work / "certificates"
    certificates.mkdir(parents=True)
    suffix = uuid.uuid4().hex[:12]
    name = f"{k3s.name}-import-storage"
    volume = f"{name}-data"
    trusted_image = f"cellctl-import-tls:{suffix}"
    try:
        _run([
            "docker", "run", "--detach", "--name", name, "--network", k3s.network,
            "--user", "0:0", "--mount", f"type=volume,src={volume},dst=/data",
            "--mount", f"type=bind,src={certificates},dst=/certificates,readonly",
            "-e", f"MINIO_ROOT_USER={MINIO_ACCESS_KEY}",
            "-e", f"MINIO_ROOT_PASSWORD={MINIO_SECRET_KEY}",
            # C6 exports ask for encryption at rest (SSE-S3), which MinIO serves only with a KMS key.
            "-e", "MINIO_KMS_SECRET_KEY=export-proof:" + base64.b64encode(os.urandom(32)).decode("ascii"),
            MINIO_IMAGE, "server", "/data", "--address", ":443", "--certs-dir", "/certificates",
        ])
        address = _container_ip(name)
        # Docker assigns the address at start; restart this owned fixture after issuing its IP certificate.
        _run(["docker", "stop", name])
        ca_pem, leaf_pem, key_pem = _disposable_tls(address, name="Disposable import storage")
        ca_path = work / "ca.crt"
        ca_path.write_bytes(ca_pem)
        (certificates / "public.crt").write_bytes(leaf_pem)
        private_key = certificates / "private.key"
        private_key.write_bytes(key_pem)
        private_key.chmod(0o600)
        _run(["docker", "start", name])
        assert _container_ip(name) == address
        # Omit the default port so the S3 signature and urllib's Host header agree.
        endpoint = f"https://{address}"
        storage = boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1",
                               aws_access_key_id=MINIO_ACCESS_KEY, aws_secret_access_key=MINIO_SECRET_KEY,
                               verify=str(ca_path))
        _wait_for(lambda: storage.list_buckets() is not None, timeout=60,
                  description="TLS import storage with verified CA and IP SAN")
        storage.create_bucket(Bucket=BUCKET_NAME)
        storage.put_bucket_versioning(Bucket=BUCKET_NAME, VersioningConfiguration={"Status": "Enabled"})
        assert storage.get_bucket_versioning(Bucket=BUCKET_NAME)["Status"] == "Enabled"
        # Trust is the sole image change; the product and baked model remain the source image's bytes.
        _trusting_image(source_image, ca_pem, trusted_image, work)
        product_hash = (
            "import hashlib,json; from pathlib import Path; "
            "roots=[Path('/app/.venv'),Path('/opt/exomem-models')]; "
            "digest=hashlib.sha256(); "
            "[(digest.update(str(p).encode()),digest.update(p.read_bytes())) "
            "for root in roots for p in sorted(root.rglob('*')) if p.is_file()]; "
            "print(json.dumps({'sha256':digest.hexdigest()}))"
        )
        identities = []
        for image in (source_image, trusted_image):
            identities.append(json.loads(_run(["docker", "run", "--rm", "--network=none",
                                              "--entrypoint=python3", image, "-c", product_hash]).stdout))
        assert identities[0] == identities[1]
        image = _import_image(k3s.name, trusted_image, repository="cellctl-import.test/exomem-cell")
        source_id = _run(["docker", "image", "inspect", "--format={{.Id}}", source_image]).stdout.strip()
        print(f"[import] source image {source_id}; trusted image {image}; product/model {identities[0]['sha256']}")
        yield {"endpoint": endpoint, "ca": ca_path, "tag": trusted_image, "image": image, "client": storage}
    finally:
        logs = _run(["docker", "logs", name], check=False)
        print(f"[import] TLS storage log:\n{logs.stdout}{logs.stderr}")
        _run(["docker", "rm", "--force", name], check=False)
        _run(["docker", "volume", "rm", "--force", volume], check=False)
        _run(["docker", "image", "rm", trusted_image], check=False)
        shutil.rmtree(work, ignore_errors=True)


@pytest.mark.skipif(not RUN_LIVE, reason="set RUN_CELLCTL_K3S_TEST=1 for the real import workflow")
# These fixed protocol cases cover acceptance and the three C5 refusal boundaries.
@pytest.mark.parametrize(("case", "expected_error"), [
    pytest.param("accepted", None, id="accepted"),
    pytest.param("unsafe-member-after-valid", "ARCHIVE_MEMBER_REFUSED", id="unsafe-member-after-valid"),
    pytest.param("wrong-age-recipient", "ARCHIVE_UNDECRYPTABLE", id="wrong-age-recipient"),
    pytest.param("substituted-ciphertext", "ARCHIVE_DIGEST_MISMATCH", id="substituted-ciphertext"),
])
def test_protected_import_waits_for_real_cleanup_pod_gc(
    k3s: K3sCluster, cell_db: CellDatabase, import_storage: dict[str, Any],
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, expected_error: str | None,
) -> None:
    """A deleted Job with a terminating Pod cannot publish done or release import admission."""
    image = import_storage["image"]
    documents = _render_platform("templates/cellctl.yaml", "templates/cloud-storage-class.yaml", settings=(
                                     "--set-json", _cell_repositories("cellctl-import.test/exomem-cell"),
                                     "--set-json", "cells.jobEgressExcept=[]"))
    storage_class = next(document for document in documents if document["kind"] == "StorageClass")
    storage_class.update(provisioner="rancher.io/local-path", reclaimPolicy="Delete",
                         volumeBindingMode="WaitForFirstConsumer")
    storage_class.pop("parameters", None)
    _kubectl(k3s.name, ["apply", "--filename=-"], documents=documents)
    _wait_for(lambda: all(
        "typeChecking" in (status := json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy",
                          policy, "--output=json"]).stdout).get("status", {}))
        and not status["typeChecking"].get("expressionWarnings")
        for policy in ("exomem-cellctl-scope", "exomem-cell-connect-guard")),
        timeout=30, description="normal controller and operator policies to type-check")
    token = _issue_sa_token(k3s, name="cellctl", namespace="exomem-cloud")
    # Load only the API endpoint and CA, then replace the admin credential with the actual SA token.
    configuration = k8s.Configuration()
    k8s_config.load_kube_config(config_file=str(k3s.kubeconfig), client_configuration=configuration)
    configuration.cert_file = configuration.key_file = None
    configuration.api_key = {"authorization": f"Bearer {token}"}
    sa_client = k8s.ApiClient(configuration)
    cluster = ClusterClient(sa_client)
    monkeypatch.setenv("AWS_CA_BUNDLE", str(import_storage["ca"]))
    cell_id, tenant_id = _cell_id(), uuid.uuid4()
    namespace = namespace_name(cell_id)
    sources = {"metrics.json": b'{"value":23,"unit":"sample"}\n',
               "notes/readme.txt": b"Neutral archive fixture.\n"}
    archive = tmp_path / "export.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        for path, content in sources.items():
            zipped.writestr(path, content)
    expected_archive = {"sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                        "bytes": archive.stat().st_size}
    expected_members = {path: {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
                        for path, content in sources.items()}
    envelope_source = (
        "import json,tarfile; from pathlib import Path; "
        "from exomem.cloud_import_envelope import Envelope,write; "
        "archive=Path('/fixture/export.zip'); "
        "envelope=Envelope(scope='Workspace',category='Exports',filename='export.zip'); "
        "stream=Path('/fixture/envelope.tar').open('wb'); write(stream,archive,envelope); stream.close(); "
        "members=tarfile.open('/fixture/envelope.tar').getmembers(); "
        "print(json.dumps({'bytes':sum(m.size for m in members),'files':len(members)}))"
    )
    declared = json.loads(_run(["docker", "run", "--rm", "--network=none", "--user", f"{os.getuid()}:{os.getgid()}",
                               "--mount", f"type=bind,src={tmp_path},dst=/fixture", "--entrypoint=python3",
                               import_storage["tag"], "-c", envelope_source]).stdout)
    if case == "unsafe-member-after-valid":
        with tarfile.open(tmp_path / "envelope.tar", "a", format=tarfile.USTAR_FORMAT) as envelope:
            content = b"Refused archive member.\n"
            member = tarfile.TarInfo("../refused.txt")
            member.size = len(content)
            envelope.addfile(member, io.BytesIO(content))
        with tarfile.open(tmp_path / "envelope.tar") as envelope:
            members = envelope.getmembers()
        declared = {"bytes": sum(member.size for member in members), "files": len(members)}

    async def sql(query: str, *args: object, role: str = "substrate_owner"):
        connection = await asyncpg.connect(cell_db.dsn(role=role))
        try:
            return await connection.fetchrow(query, *args)
        finally:
            await connection.close()

    asyncio.run(sql("INSERT INTO exomem_tenants(id) VALUES($1)", tenant_id))
    asyncio.run(sql("INSERT INTO exomem_cloud_cells(cell_id,tenant_id,desired_state) VALUES($1,$2,'running')",
                    cell_id, tenant_id))
    asyncio.run(sql("INSERT INTO exomem_cloud_settings(key,value) VALUES('cell_image',$1) "
                    "ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value", json.dumps(image)))
    # MinIO's one root credential plays the cell-data staging key cellctl holds for exports and imports.
    secrets = SecretsConfig(cell_token_key_current=b"k3s-integration-test-current-key-32b!",
                            cell_token_key_previous=None, cell_token_key_version=1,
                            cell_token_key_previous_version=None, backup_master_keys={1: b"0" * 32},
                            backup_master_key_current_version=1,
                            staging_key_id=MINIO_ACCESS_KEY, staging_application_key=MINIO_SECRET_KEY)
    cluster_config = ClusterConfig(object_storage_bucket=BUCKET_NAME,
                                    object_storage_endpoint=import_storage["endpoint"],
                                    cell_data_backup_bucket=BUCKET_NAME, cell_data_staging_bucket=BUCKET_NAME,
                                    cell_data_endpoint=import_storage["endpoint"],
                                    capacity=CapacityConfig(attachments_limit_fallback=100, headroom=5))
    volumes = FakeHetznerVolumeProvider()

    async def step():
        connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
        try:
            await reconcile_once(connection, cluster, volumes, secrets, cluster_config,
                                 config=LIVE_CONFIG)
        finally:
            await connection.close()

    def ready():
        asyncio.run(step())
        row = asyncio.run(sql("SELECT observed_state,ready FROM exomem_cloud_cells WHERE cell_id=$1", cell_id))
        observed = cluster.observe(cell_id, namespace)
        return row["observed_state"] == "running" and row["ready"] and observed.pod_ready

    def import_row():
        return asyncio.run(sql("SELECT * FROM exomem_cloud_imports WHERE import_id=$1", import_id))

    def reconciled_key():
        asyncio.run(step())
        return import_row()["recipient"] is not None

    def vault_manifest():
        # The owned local-path fixture exposes its PV; reading it adds no inspection Pod.
        result = subprocess.run(["docker", "exec", k3s.name, "tar", "cf", "-", "-C", f"{pvc_path}/vault", "."],
                                check=True, capture_output=True)
        with tarfile.open(fileobj=io.BytesIO(result.stdout)) as snapshot:
            return {member.name: {
                "type": member.type.decode("ascii"), "mode": member.mode, "uid": member.uid,
                "gid": member.gid, "size": member.size, "link": member.linkname,
                "sha256": hashlib.sha256(snapshot.extractfile(member).read()).hexdigest() if member.isfile() else None,
            } for member in snapshot}

    try:
        _wait_for(ready, timeout=360, description="actual cell-init and Cloud runtime Ready")
        statefulset = json.loads(_kubectl(k3s.name, ["get", "statefulsets", "--namespace", namespace,
                                                   "--output=json"]).stdout)["items"][0]
        runtime = statefulset["spec"]["template"]["spec"]["containers"][0]
        assert runtime["image"] == image and runtime["securityContext"]["runAsUser"] == 10001
        assert runtime["securityContext"]["readOnlyRootFilesystem"] is True
        assert runtime["resources"]["requests"]["memory"] == "512Mi"
        assert runtime["resources"]["limits"]["memory"] == "3Gi"
        assert runtime["startupProbe"]["periodSeconds"] * runtime["startupProbe"]["failureThreshold"] == 300
        pvc = json.loads(_kubectl(k3s.name, ["get", "pvc", "cell-data", "--namespace", namespace, "--output=json"]).stdout)
        pv = json.loads(_kubectl(k3s.name, ["get", "pv", pvc["spec"]["volumeName"], "--output=json"]).stdout)
        assert pv["spec"]["claimRef"]["namespace"] == namespace
        assert pv["spec"]["claimRef"]["name"] == pvc["metadata"]["name"] == "cell-data"
        assert pv["spec"]["claimRef"]["uid"] == pvc["metadata"]["uid"]
        assert pv["metadata"]["annotations"]["pv.kubernetes.io/provisioned-by"] == "rancher.io/local-path"
        pvc_path = pv["spec"]["hostPath"]["path"]
        # Suppress the unrelated scheduled backup only after the real runtime has become ready.
        asyncio.run(sql("UPDATE exomem_cloud_cells SET last_backup_at=now() WHERE cell_id=$1", cell_id))
        import_id = asyncio.run(sql("INSERT INTO exomem_cloud_imports(cell_id,kind,declared_bytes,declared_files) "
                                     "VALUES($1,'archive_members',$2,$3) RETURNING import_id", cell_id,
                                     declared["bytes"], declared["files"], role="substrate_app"))["import_id"]
        _wait_for(reconciled_key, timeout=120, description="actual prepare Job recipient")
        recipient = import_row()["recipient"]
        _wait_for(ready, timeout=360, description="C1 and runtime Ready at key_ready before the digest")
        assert import_row()["observed_state"] == "key_ready"
        print(f"[import] {case}: C1 running/ready and Pod Ready at key_ready before the digest")
        if case == "wrong-age-recipient":
            _run(["docker", "run", "--rm", "--network=none", "--user", f"{os.getuid()}:{os.getgid()}",
                  "--mount", f"type=bind,src={tmp_path},dst=/fixture", "--entrypoint=age-keygen",
                  import_storage["tag"], "-o", "/fixture/other.age"])
            other_recipient = _run(["docker", "run", "--rm", "--network=none", "--user", f"{os.getuid()}:{os.getgid()}",
                                   "--mount", f"type=bind,src={tmp_path},dst=/fixture", "--entrypoint=age-keygen",
                                   import_storage["tag"], "-y", "/fixture/other.age"]).stdout.strip()
            assert other_recipient != recipient
            recipient = other_recipient
        _run(["docker", "run", "--rm", "--network=none", "--user", f"{os.getuid()}:{os.getgid()}",
              "--mount", f"type=bind,src={tmp_path},dst=/fixture", "--entrypoint=age",
              import_storage["tag"], "-r", recipient, "-o", "/fixture/upload.age", "/fixture/envelope.tar"])
        ciphertext = (tmp_path / "upload.age").read_bytes()
        cipher_hash = hashlib.sha256(ciphertext).hexdigest()
        uploaded = ciphertext
        if case == "substituted-ciphertext":
            uploaded = ciphertext[:-1] + bytes([ciphertext[-1] ^ 1])
            assert len(uploaded) == len(ciphertext) and hashlib.sha256(uploaded).hexdigest() != cipher_hash
        asyncio.run(sql("UPDATE exomem_cloud_imports SET ciphertext_sha256=$2,ciphertext_bytes=$3 WHERE import_id=$1",
                        import_id, cipher_hash, len(ciphertext), role="substrate_app"))
        _wait_for(lambda: (asyncio.run(step()), import_row()["part_urls"] is not None)[1],
                  timeout=120, description="controller-issued multipart upload URLs")
        parts, offset = [], 0
        for part in json.loads(import_row()["part_urls"]):
            size = part["part_size_bytes"]
            request = Request(part["url"], data=uploaded[offset:offset + size], method="PUT")
            with urlopen(request, context=ssl.create_default_context(cafile=str(import_storage["ca"])), timeout=30) as response:
                assert response.status == 200
                parts.append({"part_number": part["part_number"], "etag": response.headers["ETag"]})
            offset += size
        assert offset == len(ciphertext)
        _wait_for(ready, timeout=360, description="C1 and runtime Ready after actual PUT before completion")
        assert import_row()["observed_state"] == "key_ready"
        print(f"[import] {case}: C1 running/ready and Pod Ready after actual PUT before completion")
        before = vault_manifest()
        asyncio.run(sql("UPDATE exomem_cloud_imports SET requested_state='uploaded',part_etags=$2 WHERE import_id=$1",
                        import_id, json.dumps(parts), role="substrate_app"))

        def import_launched():
            if not cluster.observe_import_jobs(namespace, str(import_id))["import"].exists:
                asyncio.run(step())
            return cluster.observe_import_jobs(namespace, str(import_id))["import"].exists

        _wait_for(import_launched, timeout=120, description="controller-launched protected import Job")
        # Observe without reconciliation so cleanup cannot delete a failed Job's termination report.
        _wait_for(lambda: (job := cluster.observe_import_jobs(namespace, str(import_id))["import"]).succeeded or job.failed,
                  timeout=180, description="actual protected import termination report")
        completed = cluster.observe_import_jobs(namespace, str(import_id))["import"]
        if expected_error is None:
            assert completed.succeeded and completed.report == {"ok": True, "files": declared["files"], "bytes": declared["bytes"]}
        else:
            assert completed.failed and completed.report == {"ok": False, "error": expected_error}
            assert vault_manifest() == before
        print(f"[import] {case}: actual termination {json.dumps(completed.report, sort_keys=True)}")
        assert cluster.observe(cell_id, namespace).statefulset_replicas == 0
        held = asyncio.run(sql("SELECT hold_kind,ready FROM exomem_cloud_cells WHERE cell_id=$1", cell_id))
        assert held["hold_kind"] == "import" and held["ready"] is False
        cleanup_name = job_name(str(import_id), "cleanup")

        def cleanup_launched():
            if not cluster.observe_import_jobs(namespace, str(import_id))["cleanup"].exists:
                asyncio.run(step())
            return cluster.observe_import_jobs(namespace, str(import_id))["cleanup"].exists

        _wait_for(cleanup_launched, timeout=60, description="controller-launched local cleanup Job")
        _wait_for(lambda: cluster.observe_import_jobs(namespace, str(import_id))["cleanup"].succeeded,
                  timeout=120, description="actual local cleanup Job success")
        if expected_error is not None:
            assert vault_manifest() == before
        cleanup_pod = json.loads(_kubectl(k3s.name, ["get", "pods", "--namespace", namespace,
                                  f"--selector=batch.kubernetes.io/job-name={cleanup_name}", "--output=json"]).stdout)["items"][0]
        pod_name = cleanup_pod["metadata"]["name"]
        _kubectl(k3s.name, ["patch", "pod", pod_name, "--namespace", namespace, "--type=merge",
                          "--patch", json.dumps({"metadata": {"finalizers": ["proof.example/retain-cleanup"]}})])
        asyncio.run(step())
        _wait_for(lambda: not cluster.observe_import_jobs(namespace, str(import_id))["cleanup"].exists,
                  timeout=60, description="cleanup Job controller deletion")
        _wait_for(lambda: json.loads(_kubectl(k3s.name, ["get", "pod", pod_name, "--namespace", namespace,
                                   "--output=json"]).stdout)["metadata"].get("deletionTimestamp") is not None,
                  timeout=60, description="retained cleanup Pod entering termination")
        asyncio.run(step())
        assert import_row()["observed_state"] == "cleanup_stopping"
        observed = cluster.observe(cell_id, namespace)
        assert observed.statefulset_replicas == 0
        held = asyncio.run(sql("SELECT hold_kind,ready FROM exomem_cloud_cells WHERE cell_id=$1", cell_id))
        assert held["hold_kind"] == "import" and held["ready"] is False
        with pytest.raises(asyncpg.UniqueViolationError):
            asyncio.run(sql("INSERT INTO exomem_cloud_imports(cell_id,kind,declared_bytes,declared_files) "
                            "VALUES($1,'archive_members',$2,$3)", cell_id, declared["bytes"],
                            declared["files"], role="substrate_app"))
        print("[import] cleanup Job absent, terminating Pod present: cleanup_stopping, replicas=0, admission occupied")
        _kubectl(k3s.name, ["patch", "pod", pod_name, "--namespace", namespace, "--type=merge",
                          "--patch", '{"metadata":{"finalizers":[]}}'])
        _wait_for(lambda: all(not job.exists and not job.pods_present
                  for job in cluster.observe_import_jobs(namespace, str(import_id)).values()),
                  timeout=60, description="every import phase Job and Pod absent")
        asyncio.run(step())
        terminal = "done" if expected_error is None else "failed"
        assert import_row()["observed_state"] == terminal and import_row()["error_code"] == expected_error
        _wait_for(ready, timeout=360, description="terminal import and actual Cloud runtime Ready again")
        assert asyncio.run(sql("SELECT hold_kind FROM exomem_cloud_cells WHERE cell_id=$1", cell_id))["hold_kind"] is None
        # C5 must admit a successor only after cleanup; roll back this admission probe.
        async def successor_admitted():
            connection = await asyncpg.connect(cell_db.dsn(role="substrate_app"))
            try:
                transaction = connection.transaction()
                await transaction.start()
                successor = await connection.fetchval(
                    "INSERT INTO exomem_cloud_imports(cell_id,kind,declared_bytes,declared_files) "
                    "VALUES($1,'archive_members',$2,$3) RETURNING import_id", cell_id,
                    declared["bytes"], declared["files"])
                await transaction.rollback()
                return successor is not None
            finally:
                await connection.close()

        assert asyncio.run(successor_admitted())
        for phase in PHASES:
            observed_job = cluster.observe_import_jobs(namespace, str(import_id))[phase]
            assert not observed_job.exists and not observed_job.pods_present
        key = f"cells/{cell_id}/imports/{import_id}.age"
        storage = import_storage["client"]
        assert not storage.list_multipart_uploads(Bucket=BUCKET_NAME, Prefix=key).get("Uploads")
        versions = storage.list_object_versions(Bucket=BUCKET_NAME, Prefix=key)
        assert not versions.get("Versions") and not versions.get("DeleteMarkers")
        inspect = f"""
import gzip, hashlib, json, os, stat
from pathlib import Path
from exomem import archive_members, state_paths
from exomem.governance.principal import OWNER_AUDIENCE, RequestPrincipal, request_scope
vault = Path('/data/vault')
receipt_path = state_paths.vault_state_dir(vault) / 'cloud-imports' / '{import_id}.json'
assert Path('/data/host').is_dir() and os.getuid() == 10001
assert not (vault / '_Imports' / '{import_id}').exists()
assert not (vault.parent / '.import-keys' / '{import_id}').exists()
assert not (vault.parent / '.import-{import_id}').exists()
"""
        if expected_error is None:
            inspect += f"""
receipt = json.loads(receipt_path.read_text())
with request_scope(RequestPrincipal(audience_id=OWNER_AUDIENCE, surface='proof', issuer_family='proof')):
    manifest = archive_members.read_manifest(vault, receipt['manifest'])
    assert manifest is not None
    members = {{member['path']: {{'sha256': hashlib.sha256(gzip.decompress((vault / Path(receipt['manifest']).parent / member['blob']).read_bytes())).hexdigest(), 'bytes': len(gzip.decompress((vault / Path(receipt['manifest']).parent / member['blob']).read_bytes()))}} for member in manifest.members}}
    assert members == {expected_members!r}
    assert {{member['path']: {{key: member[key] for key in ('sha256', 'bytes')}} for member in manifest.members}} == {expected_members!r}
    assert {{key: manifest.archive[key] for key in ('sha256', 'bytes')}} == {expected_archive!r}
assert receipt['request'] == {{'import_id': '{import_id}', 'cell_id': '{cell_id}', 'kind': 'archive_members', 'ciphertext_sha256': '{cipher_hash}', 'ciphertext_bytes': {len(ciphertext)}, 'declared_bytes': {declared['bytes']}, 'declared_files': {declared['files']}}}
assert receipt['result'] == {{'ok': True, 'files': {declared['files']}, 'bytes': {declared['bytes']}}}
assert stat.S_IMODE(receipt_path.stat().st_mode) == 0o600
print(json.dumps({{'receipt': True, 'raw_manifest': True, 'archive': manifest.archive, 'members': members, 'identity_staging_adoption_absent': True}}, sort_keys=True))
"""
        else:
            inspect += "assert not receipt_path.exists()\nprint('refusal receipt and import paths absent')\n"
            assert vault_manifest() == before
            print(f"[import] {case}: all {len(before)} canonical vault entries unchanged before/refusal/cleanup/restart")
        runtime_pod = json.loads(_kubectl(k3s.name, ["get", "pods", "--namespace", namespace,
                                      f"--selector=!{JOB_KIND_LABEL}", "--output=json"]).stdout)["items"][0]
        inspected = _exec_py(k3s.name, namespace, runtime_pod["metadata"]["name"], inspect)
        print(f"[import] final PVC proof: {inspected.stdout.strip()}")
    except BaseException:
        _print_job_diagnostics(k3s.name, namespace, "import")
        for args in (["describe", "pods"], ["logs", "statefulset/cell", "--all-containers", "--tail=100"]):
            diagnostics = _kubectl(k3s.name, [*args, "--namespace", namespace], check=False)
            print(f"[import] runtime diagnostics:\n{diagnostics.stdout}{diagnostics.stderr}")
        raise
    finally:
        sa_client.close()
        _kubectl(k3s.name, ["delete", "namespace", namespace, "--ignore-not-found", "--wait=false"], check=False)
        for path in (archive, tmp_path / "envelope.tar", tmp_path / "upload.age", tmp_path / "other.age"):
            path.unlink(missing_ok=True)


@pytest.mark.skipif(not RUN_LIVE, reason="set RUN_CELLCTL_K3S_TEST=1 for the real export workflow")
# C6 branches on whether the hold must stop a runtime or keep a stopped cell stopped.
@pytest.mark.parametrize("desired_state", ["running", "stopped"])
def test_owner_export_packs_the_real_volume_and_serves_one_verified_archive(
    k3s: K3sCluster, cell_db: CellDatabase, import_storage: dict[str, Any],
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, desired_state: str,
) -> None:
    """C6: the real pause Job copies the cell's volume under the export hold, and
    the pack and upload Jobs stream the copy through the real job egress; only
    the verified version is served, a stopped cell's runtime never starts, and
    expiry deletes every version."""
    image = import_storage["image"]
    documents = _render_platform("templates/cellctl.yaml", "templates/cloud-storage-class.yaml", settings=(
                                     "--set-json", _cell_repositories("cellctl-import.test/exomem-cell"),
                                     "--set-json", "cells.jobEgressExcept=[]"))
    storage_class = next(document for document in documents if document["kind"] == "StorageClass")
    storage_class.update(provisioner="rancher.io/local-path", reclaimPolicy="Delete",
                         volumeBindingMode="WaitForFirstConsumer")
    storage_class.pop("parameters", None)
    _kubectl(k3s.name, ["apply", "--filename=-"], documents=documents)
    _wait_for(lambda: all(
        "typeChecking" in (status := json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy",
                          policy, "--output=json"]).stdout).get("status", {}))
        and not status["typeChecking"].get("expressionWarnings")
        for policy in ("exomem-cellctl-scope", "exomem-cell-connect-guard")),
        timeout=30, description="normal controller and operator policies to type-check")
    token = _issue_sa_token(k3s, name="cellctl", namespace="exomem-cloud")
    configuration = k8s.Configuration()
    k8s_config.load_kube_config(config_file=str(k3s.kubeconfig), client_configuration=configuration)
    configuration.cert_file = configuration.key_file = None
    configuration.api_key = {"authorization": f"Bearer {token}"}
    sa_client = k8s.ApiClient(configuration)
    cluster = ClusterClient(sa_client)
    monkeypatch.setenv("AWS_CA_BUNDLE", str(import_storage["ca"]))
    cell_id, tenant_id = _cell_id(), uuid.uuid4()
    namespace = namespace_name(cell_id)
    storage = import_storage["client"]

    async def sql(query: str, *args: object, role: str = "substrate_owner"):
        connection = await asyncpg.connect(cell_db.dsn(role=role))
        try:
            return await connection.fetchrow(query, *args)
        finally:
            await connection.close()

    asyncio.run(sql("INSERT INTO exomem_tenants(id) VALUES($1)", tenant_id))
    asyncio.run(sql("INSERT INTO exomem_cloud_cells(cell_id,tenant_id,desired_state) VALUES($1,$2,'running')",
                    cell_id, tenant_id))
    asyncio.run(sql("INSERT INTO exomem_cloud_settings(key,value) VALUES('cell_image',$1) "
                    "ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value", json.dumps(image)))
    # MinIO's one root credential plays the cell-data staging key cellctl holds for exports and imports.
    secrets = SecretsConfig(cell_token_key_current=b"k3s-integration-test-current-key-32b!",
                            cell_token_key_previous=None, cell_token_key_version=1,
                            cell_token_key_previous_version=None, backup_master_keys={1: b"0" * 32},
                            backup_master_key_current_version=1,
                            staging_key_id=MINIO_ACCESS_KEY, staging_application_key=MINIO_SECRET_KEY)
    cluster_config = ClusterConfig(object_storage_bucket=BUCKET_NAME,
                                    object_storage_endpoint=import_storage["endpoint"],
                                    cell_data_backup_bucket=BUCKET_NAME, cell_data_staging_bucket=BUCKET_NAME,
                                    cell_data_endpoint=import_storage["endpoint"],
                                    capacity=CapacityConfig(attachments_limit_fallback=100, headroom=5))
    volumes = FakeHetznerVolumeProvider()
    # The real runtime needs longer than LIVE_CONFIG's 20 s to be ready, and the running case ends in an upgrade.
    export_config = replace(LIVE_CONFIG, upgrade_ready_deadline=timedelta(minutes=5))
    rules = _native_deploy_tier_rules(_cell_repositories("cellctl-import.test/exomem-cell"))
    second_image: str | None = None

    async def step():
        connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
        try:
            await reconcile_once(connection, cluster, volumes, secrets, cluster_config, config=export_config)
        finally:
            await connection.close()

    def cell():
        return asyncio.run(sql("SELECT * FROM exomem_cloud_cells WHERE cell_id=$1", cell_id))

    def settled(state: str):
        def check():
            asyncio.run(step())
            observed = cluster.observe(cell_id, namespace)
            row = cell()
            serving = row["ready"] and observed.pod_ready if state == "running" else not observed.pod_exists
            return row["observed_state"] == state and row["hold_kind"] is None and serving
        return check

    try:
        # Task 4.9: the whole export runs under the deploy tier's native admission rules, which confine
        # cellctl's Jobs to the image of the cell's own StatefulSet.
        _kubectl(k3s.name, ["apply", "--filename=-"], documents=rules)
        _wait_for_policies_to_type_check(k3s.name, *(doc["metadata"]["name"] for doc in rules
                                                     if doc["kind"] == "ValidatingAdmissionPolicy"))
        _wait_for(settled("running"), timeout=360, description="actual cell-init and Cloud runtime Ready")
        # The rules bite: cellctl's own prepare Job on another image, without the release label, is refused for
        # cellctl's identity. So an export that passes below ran its Jobs on the cell's image, not past absent rules.
        native = next(validation["message"] for doc in rules if doc["metadata"]["name"] == "exomem-cell-job-image"
                      and doc["kind"] == "ValidatingAdmissionPolicy" for validation in doc["spec"]["validations"])
        other_image_job = render_prepare_job(
            CellManifestSpec(cell_id=cell_id, image=image, replicas=0, read_only=False),
            node="probe-node", image="cellctl-import.test/exomem-cell@sha256:" + "0" * 64)
        del other_image_job["metadata"]["labels"][JOB_IMAGE_CHECK_LABEL]

        def other_image_refused() -> bool:
            refusal = _kubectl(k3s.name, ["--as=system:serviceaccount:exomem-cloud:cellctl", "create", "--dry-run=server",
                                          "--filename=-"], documents=[other_image_job], check=False)
            assert refusal.returncode != 0 and native in refusal.stderr, refusal.stdout + refusal.stderr
            return True

        _wait_for(other_image_refused, timeout=60, interval=2,
                  description="the native Job rule to refuse a Job on another image than the cell's")
        if desired_state == "running":
            second_image = _derive_release_image(k3s, import_storage["tag"], tmp_path / "second-release")
        # Suppress the unrelated scheduled backup only after the real runtime has become ready.
        asyncio.run(sql("UPDATE exomem_cloud_cells SET last_backup_at=now() WHERE cell_id=$1", cell_id))
        if desired_state == "stopped":
            asyncio.run(sql("UPDATE exomem_cloud_cells SET desired_state='stopped' WHERE cell_id=$1", cell_id,
                            role="substrate_app"))
            _wait_for(settled("stopped"), timeout=180, description="runtime stopped before the export")
        export_id = asyncio.run(sql("INSERT INTO exomem_cloud_exports(cell_id) VALUES($1) RETURNING export_id",
                                    cell_id, role="substrate_app"))["export_id"]
        seen: list[tuple[int | None, bool]] = []
        # One entry per pass of the running case: the export's state, the image of the cell's StatefulSet, the
        # rollout's wait code, whether the rollout already targets the second image, and the StatefulSet's hold.
        trail: list[tuple[str, str | None, str | None, bool, str | None]] = []
        step_images: dict[str, set[str]] = {}

        def export_row():
            return asyncio.run(sql("SELECT * FROM exomem_cloud_exports WHERE export_id=$1", export_id))

        def retarget_after_the_pause(row) -> bool:
            if second_image is None or json.loads(row["packing_report"] or "{}").get("step") != TRANSFER:
                return False
            asyncio.run(sql("INSERT INTO exomem_cloud_settings(key,value) VALUES('cell_image',$1) "
                            "ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value", json.dumps(second_image)))
            return True

        def record_pass(row, observed, retargeted: bool) -> None:
            rollout = asyncio.run(sql("SELECT error_code FROM exomem_cloud_rollout WHERE id=1"))
            trail.append((row["observed_state"], observed.statefulset_image, rollout and rollout["error_code"], retargeted,
                          observed.statefulset_hold_kind))
            jobs = json.loads(_kubectl(k3s.name, ["get", "jobs", "--namespace", namespace, "--output=json"]).stdout)["items"]
            for item in jobs:
                for name in (PAUSE, UPLOAD, PACK, VERIFY):
                    if item["metadata"]["name"] == export_job_name(str(export_id), name):
                        step_images.setdefault(name, set()).update(
                            container["image"] for container in item["spec"]["template"]["spec"]["containers"])

        retargeted = False

        def packed():
            nonlocal retargeted
            asyncio.run(step())
            observed = cluster.observe(cell_id, namespace)
            seen.append((observed.statefulset_replicas, observed.pod_exists))
            row = export_row()
            if second_image is not None:
                retargeted = retargeted or retarget_after_the_pause(row)
                record_pass(row, observed, retargeted)
            return row["observed_state"] in ("ready", "failed")

        _wait_for(packed, timeout=360, interval=2, description="actual export Job and verified completion")
        ready = export_row()
        print(f"[export] {desired_state}: actual report {ready['packing_report']}")
        # cellctl marks the row ready only after the verify Job's report matched it, and removes that Job.
        assert (ready["observed_state"], ready["error_code"]) == ("ready", None)
        assert ready["archive_bytes"] == storage.head_object(
            Bucket=BUCKET_NAME, Key=f"cells/{cell_id}/exports/{export_id}.zip",
            VersionId=ready["archive_version_id"])["ContentLength"]
        measured = cell()
        assert 0 <= measured["used_bytes"] <= measured["filesystem_bytes"] and measured["usage_observed_at"]
        if second_image is not None:
            packing = [entry for entry in trail if entry[0] == "packing"]
            # Pack, upload and verification ran on the pause image, though the rollout already targeted another.
            assert retargeted and any(entry[3] for entry in packing), trail
            assert {PACK, UPLOAD, VERIFY} <= set(step_images), step_images
            assert all(images == {image} for images in step_images.values()), (step_images, image, second_image)
            # The rollout said why it waited, and the cell kept the pause image until verification ended.
            assert CANARY_EXPORTING in {entry[2] for entry in packing if entry[3]}, trail
            assert {entry[1] for entry in packing} == {image}, trail
            assert {entry[4] for entry in packing} <= {None, "export"}, trail

            def upgrade_started() -> bool:
                asyncio.run(step())
                row, observed = cell(), cluster.observe(cell_id, namespace)
                # _wait_for reports the last assertion if the upgrade never starts.
                assert row["hold_kind"] == "upgrade" and observed.statefulset_upgrade_target == second_image, (
                    row["hold_kind"], row["observed_state"], row["last_error_code"],
                    observed.statefulset_hold_kind, observed.statefulset_upgrade_target)
                return True

            _wait_for(upgrade_started, timeout=300, interval=2,
                      description="the upgrade to the second image once the export's verification ended")
            print(f"[export] running: upgrade started only after verification; waited as {CANARY_EXPORTING}; "
                  f"pack, upload and verify ran on the pause image {sorted(step_images)}")
        # With a second release pending, the released hold went to the upgrade. Its own backup and restart are
        # the lifecycle case's subject, so the rest of this case needs only the export row and the bucket.
        if second_image is None:
            _wait_for(settled(desired_state), timeout=360, description="export hold released, desired state again")
        assert not [step for step in (PAUSE, UPLOAD, PACK, VERIFY)
                    if cluster.observe_export_job(namespace, str(export_id), step=step).present]
        if desired_state == "stopped":
            assert {replicas for replicas, _pod in seen} == {0} and not any(pod for _replicas, pod in seen)
            print(f"[export] stopped: {len(seen)} passes, StatefulSet replicas always 0, no runtime pod")

        asyncio.run(sql("UPDATE exomem_cloud_exports SET link_requested_at=now() WHERE export_id=$1", export_id,
                        role="substrate_app"))
        asyncio.run(step())
        linked = export_row()
        with urlopen(linked["download_url"], context=ssl.create_default_context(cafile=str(import_storage["ca"])),
                     timeout=60) as response:
            archive = response.read()
            assert response.headers["Content-Disposition"].startswith("attachment;")
        assert hashlib.sha256(archive).hexdigest() == ready["archive_sha256"]
        (tmp_path / "export.zip").write_bytes(archive)
        verify = (
            "import json; from exomem.vault_portability import verify_export_archive; "
            f"v=verify_export_archive('/fixture/export.zip', expected_cell_id='{cell_id}'); "
            "print(json.dumps({'files': len(v.manifest['files']), 'sha256': v.archive_sha256}))"
        )
        verified = json.loads(_run(["docker", "run", "--rm", "--network=none", "--user", f"{os.getuid()}:{os.getgid()}",
                                    "--mount", f"type=bind,src={tmp_path},dst=/fixture", "--entrypoint=python3",
                                    import_storage["tag"], "-c", verify]).stdout)
        assert verified["sha256"] == ready["archive_sha256"] and verified["files"] > 0
        print(f"[export] {desired_state}: downloaded archive verifies: {json.dumps(verified, sort_keys=True)}")

        # Stands in for the TTL passing: cellctl reads expires_at from the row.
        asyncio.run(sql("UPDATE exomem_cloud_exports SET expires_at=now() - interval '1 second' WHERE export_id=$1",
                        export_id))
        asyncio.run(step())
        expired = export_row()
        assert expired["observed_state"] == "expired" and expired["download_url"] is None
        key = f"cells/{cell_id}/exports/{export_id}.zip"
        versions = storage.list_object_versions(Bucket=BUCKET_NAME, Prefix=key)
        assert not versions.get("Versions") and not versions.get("DeleteMarkers")
        assert not storage.list_multipart_uploads(Bucket=BUCKET_NAME, Prefix=key).get("Uploads")
        print(f"[export] {desired_state}: expired, every version of {key} deleted")
    except BaseException:
        _print_job_diagnostics(k3s.name, namespace, "export")
        for args in (["describe", "pods"], ["logs", "statefulset/cell", "--all-containers", "--tail=100"]):
            diagnostics = _kubectl(k3s.name, [*args, "--namespace", namespace], check=False)
            print(f"[export] runtime diagnostics:\n{diagnostics.stdout}{diagnostics.stderr}")
        raise
    finally:
        sa_client.close()
        # The cluster's later cases run without the rules, so their bindings stop denying. They are not deleted: after
        # its last binding is gone the pinned K3s no longer reads StatefulSet params, so a cell made when the rules
        # are applied again reads as "no params found".
        for binding in (doc["metadata"]["name"] for doc in rules if doc["kind"] == "ValidatingAdmissionPolicyBinding"):
            _kubectl(k3s.name, ["patch", "validatingadmissionpolicybinding", binding, "--type=merge",
                                "--patch", '{"spec":{"validationActions":["Audit"]}}'], check=False)
        _kubectl(k3s.name, ["delete", "namespace", namespace, "--ignore-not-found", "--wait=false"], check=False)
        (tmp_path / "export.zip").unlink(missing_ok=True)


@pytest.mark.skipif(not RUN_LIVE, reason="set RUN_CELLCTL_K3S_TEST=1 to run the real-cluster test")
@pytest.mark.parametrize(
    ("verification", "verifier_outage"),
    [(False, False), (True, False), (False, True)],
    ids=["lifecycle", "restic_verification", "image_verifier_outage"],
)
def test_cellctl_against_a_real_k3s_cluster(
    request: pytest.FixtureRequest, cell_db: CellDatabase, monkeypatch: pytest.MonkeyPatch,
    verification: bool, verifier_outage: bool,
) -> None:
    k3s: K3sCluster = request.getfixturevalue("outage_k3s" if verifier_outage else "k3s")
    # === setup: images, RBAC/VAP/StorageClass, the real cellctl identity ===

    print("[3.10] building and importing the stand-in cell images (good + never-ready)")
    good_tag = _build_verification_image() if verification else _build_standin_image(IMAGE_DIR)
    good_image = _import_image(k3s.name, good_tag, repository=STANDIN_REPOSITORY)
    broken_image = None if verification else _import_image(
        k3s.name, _build_standin_image(BROKEN_IMAGE_DIR), repository=STANDIN_REPOSITORY,
    )
    repository, _, digest = good_image.partition("@")
    assert digest

    release_pairs: list[dict[str, str]] = []
    if verifier_outage:
        monkeypatch.syspath_prepend(str(REPO_ROOT / "tests"))
        from test_hosted_k3s_admission import (
            RELEASE_BUILDER,
            RELEASE_CLOUD_IMAGE,
            _cellctl_applies,
            install_deploy_tier,
            stop_image_admission,
        )

        release_pairs = [{"repository": RELEASE_CLOUD_IMAGE.split("@")[0], "builder": RELEASE_BUILDER}]
    cell_repositories = _cell_repositories(repository, extra=release_pairs)

    print("[3.10] rendering cellctl RBAC/ValidatingAdmissionPolicy/StorageClass from the platform chart")
    rendered = _run(
        [
            HELM, "template", "cellctl-k3s-test", str(PLATFORM_CHART),
            "--namespace", "exomem-platform",
            "--values", str(PLATFORM_CHART / "values.validation.yaml"),
            "--set-json", cell_repositories,
            # This cellctl renders job-egress with no except list, so MinIO on
            # the docker network stays reachable; the admission policy pins
            # job-egress to the chart's list, which must match.
            "--set-json", "cells.jobEgressExcept=[]",
            "--set", "cloudGateway.enabled=false",
            "--set", "cloudIngress.enabled=false",
            "--set", "cert-manager.enabled=false",
            "--show-only", "templates/cellctl.yaml",
            "--show-only", "templates/cloud-storage-class.yaml",
        ]
    ).stdout
    documents = [doc for doc in yaml.safe_load_all(rendered) if isinstance(doc, dict)]
    kinds = {doc["kind"] for doc in documents}
    assert {"Namespace", "ServiceAccount", "ClusterRole", "ClusterRoleBinding", "ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding", "StorageClass"} <= kinds

    cluster_role = next(doc for doc in documents if doc["kind"] == "ClusterRole")
    namespaces_rule = next(r for r in cluster_role["rules"] if r["resources"] == ["namespaces"])
    assert set(namespaces_rule["verbs"]) == {"get", "list", "watch", "create", "patch", "delete"}, (
        "D4 amendment: namespaces rule must be exactly get/list/watch/create/patch/delete"
    )

    excluded = {"StorageClass", "Deployment"} if verification else {"StorageClass"}
    non_storage_docs = [doc for doc in documents if doc["kind"] not in excluded]
    storage_doc = next(doc for doc in documents if doc["kind"] == "StorageClass")
    _kubectl(k3s.name, ["apply", "--filename=-"], documents=non_storage_docs)
    # exomem-cloud is default-deny (cellctl.yaml), so the gateway-labelled
    # probe below reaches a cell only through the chart's own gateway
    # NetworkPolicy. Apply that policy alone; the gateway Deployment itself
    # is not part of this test.
    gateway_rendered = _run(
        [
            HELM, "template", "cellctl-k3s-test", str(PLATFORM_CHART),
            "--namespace", "exomem-platform",
            "--values", str(PLATFORM_CHART / "values.validation.yaml"),
            "--set-json", cell_repositories,
            # This cellctl renders job-egress with no except list, so MinIO on
            # the docker network stays reachable; the admission policy pins
            # job-egress to the chart's list, which must match.
            "--set-json", "cells.jobEgressExcept=[]",
            "--set", "cloudIngress.enabled=false",
            "--set", "cert-manager.enabled=false",
            "--show-only", "templates/cloud-gateway.yaml",
        ]
    ).stdout
    gateway_policy = next(
        doc
        for doc in yaml.safe_load_all(gateway_rendered)
        if isinstance(doc, dict) and doc["kind"] == "NetworkPolicy" and doc["metadata"]["name"] == "exomem-cloud-gateway"
    )
    _kubectl(k3s.name, ["apply", "--filename=-"], documents=[gateway_policy])
    local_path_class = copy.deepcopy(storage_doc)
    local_path_class["provisioner"] = "rancher.io/local-path"
    local_path_class.pop("parameters", None)
    local_path_class["reclaimPolicy"] = "Delete"
    local_path_class["volumeBindingMode"] = "WaitForFirstConsumer"
    _kubectl(k3s.name, ["apply", "--filename=-"], documents=[local_path_class])

    def _policy_type_checked() -> bool:
        status = json.loads(
            _kubectl(k3s.name, ["get", "validatingadmissionpolicy", "exomem-cellctl-scope", "--output=json"]).stdout
        ).get("status", {})
        if "typeChecking" not in status:
            return False
        assert status["typeChecking"].get("expressionWarnings", []) == [], status["typeChecking"]
        return True

    _wait_for(_policy_type_checked, timeout=30, description="ValidatingAdmissionPolicy exomem-cellctl-scope to type-check")

    # D9: the key custodian's identity, RBAC and admission policy are applied as the chart renders them.
    # Only its Deployment and NetworkPolicies are left out: there is no custodian image to run here, and
    # these cases act through its service account by impersonation. The default private-range egress
    # exclusions stay, because the custodian template refuses to render without them.
    custodian_documents = [
        document for document in _render_platform("templates/key-custodian.yaml",
                                                  settings=CUSTODIAN)
        if document["kind"] not in {"Deployment", "NetworkPolicy"}
    ]
    assert {"Namespace", "ServiceAccount", "ClusterRole", "ClusterRoleBinding", "Role", "RoleBinding",
            "ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"} == {
        document["kind"] for document in custodian_documents}
    _kubectl(k3s.name, ["apply", "--filename=-"], documents=custodian_documents)
    _wait_for(lambda: "typeChecking" in json.loads(_kubectl(
        k3s.name, ["get", "validatingadmissionpolicy", "exomem-key-custodian-scope", "--output=json"]
    ).stdout).get("status", {}), timeout=30, description="ValidatingAdmissionPolicy exomem-key-custodian-scope to type-check")
    custodian_status = json.loads(_kubectl(
        k3s.name, ["get", "validatingadmissionpolicy", "exomem-key-custodian-scope", "--output=json"]
    ).stdout)["status"]["typeChecking"]
    assert custodian_status.get("expressionWarnings", []) == [], custodian_status

    # === the real cellctl ServiceAccount is the cluster client for every
    # functional scenario below (ruling: rerun under the real SA's token,
    # not an admin kubeconfig). Built from an issued TokenRequest, i.e. "a
    # kubeconfig built from a token issued for that ServiceAccount". ===

    token = _issue_sa_token(k3s, name="cellctl", namespace="exomem-cloud", duration="60m")
    sa_client = _sa_api_client(k3s, token=token)
    cluster = ClusterClient(sa_client)

    print("[3.10] scenario: the real cellctl ServiceAccount can now read a Namespace (D4 amendment)")
    # A namespace that does not exist yet must come back as "does not exist",
    # not a 403 -- proves the widened RBAC actually took effect, in contrast
    # to the earlier round's reproduced 403 under the old rule.
    probe_observation = cluster.observe("nonexistent-probe", "exo-cell-" + _cell_id())
    assert probe_observation.namespace_exists is False

    cell_id = _cell_id()
    namespace = namespace_name(cell_id)
    tenant_id = uuid.uuid4()
    admin_dsn = cell_db.dsn(role="substrate_owner")
    app_dsn = cell_db.dsn(role="exomem_cellctl")

    async def _exec_admin(sql: str, *args: object) -> None:
        connection = await asyncpg.connect(admin_dsn)
        try:
            await connection.execute(sql, *args)
        finally:
            await connection.close()

    async def _fetchval(sql: str, *args: object) -> object:
        connection = await asyncpg.connect(admin_dsn)
        try:
            return await connection.fetchval(sql, *args)
        finally:
            await connection.close()

    asyncio.run(
        _exec_admin("INSERT INTO exomem_tenants (id) VALUES ($1)", tenant_id)
    )
    asyncio.run(
        _exec_admin(
            "INSERT INTO exomem_cloud_cells (cell_id, tenant_id, desired_state, desired_image) "
            "VALUES ($1, $2, 'running', NULL)",
            cell_id,
            tenant_id,
        )
    )
    asyncio.run(
        _exec_admin("INSERT INTO exomem_cloud_settings (key, value) VALUES ('cell_image', $1) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", json.dumps(good_image))
    )

    secrets_config = SecretsConfig(
        cell_token_key_current=b"k3s-integration-test-current-key-32b!",
        cell_token_key_previous=None,
        cell_token_key_version=1,
        cell_token_key_previous_version=None,
        backup_master_keys={1: b"0" * 32},
        backup_master_key_current_version=1,
        staging_key_id=MINIO_ACCESS_KEY,
        staging_application_key=MINIO_SECRET_KEY,
    )
    cluster_config = ClusterConfig(
        object_storage_bucket=BUCKET_NAME,
        object_storage_endpoint=f"http://{k3s.minio_ip}:443",
        cell_data_backup_bucket=BUCKET_NAME,
        cell_data_staging_bucket=BUCKET_NAME,
        cell_data_endpoint=f"http://{k3s.minio_ip}:443",
        # K3s here has no Hetzner CSI driver, so its CSINode carries no
        # allocatable count: D9's fallback is how a rehearsal publishes slots.
        capacity=CapacityConfig(attachments_limit_fallback=100, headroom=5),
    )
    # D9: the cell's backup key is the Secret the key custodian's identity creates below, holding
    # MinIO's one root credential.
    fake_hetzner = FakeHetznerVolumeProvider()

    async def _pass(now: datetime | None = None, config: ReconcileConfig = LIVE_CONFIG) -> None:
        connection = await asyncpg.connect(app_dsn)
        try:
            await reconcile_once(connection, cluster, fake_hetzner, secrets_config, cluster_config,
                                 config=config, now=now or datetime.now(UTC))
        finally:
            await connection.close()

    async def _row() -> asyncpg.Record:
        connection = await asyncpg.connect(app_dsn)
        try:
            return await connection.fetchrow("SELECT * FROM exomem_cloud_cells WHERE cell_id = $1", cell_id)
        finally:
            await connection.close()

    async def _rollout_row() -> asyncpg.Record:
        connection = await asyncpg.connect(app_dsn)
        try:
            return await connection.fetchrow("SELECT * FROM exomem_cloud_rollout WHERE id = 1")
        finally:
            await connection.close()

    def _reconciled_to(*states: str) -> bool:
        asyncio.run(_pass())
        return asyncio.run(_row())["observed_state"] in states

    def _pod_name() -> str:
        # Excludes backup/restore Job pods (same label k8s_client.py uses to
        # tell them apart from the StatefulSet's own pod): a Job's pod can
        # still be around under its ttlSecondsAfterFinished window, and
        # counting it here would make this assert exactly the wrong thing.
        pods = json.loads(
            _kubectl(
                k3s.name,
                ["get", "pods", "--namespace", namespace, f"--selector=!{JOB_KIND_LABEL}", "--output=json"],
            ).stdout
        )["items"]
        assert len(pods) == 1, pods
        return pods[0]["metadata"]["name"]

    def _assert_owner_only_modes_intact(pod: str) -> None:
        source = (
            "import os, stat, json; "
            "d = oct(stat.S_IMODE(os.stat('/data/host').st_mode)); "
            "f = oct(stat.S_IMODE(os.stat('/data/host/canary.txt').st_mode)); "
            "print(json.dumps({'dir': d, 'file': f}))"
        )
        result = json.loads(_exec_py(k3s.name, namespace, pod, source).stdout)
        assert result["dir"] == "0o700", result
        assert result["file"] == "0o600", result

    # === scenario: create + converge to running on the real cluster, under
    # the real cellctl ServiceAccount's own RBAC. ===

    print("[3.10] scenario: create + converge to running under the real cellctl ServiceAccount")

    def _converged() -> bool:
        asyncio.run(_pass())
        row = asyncio.run(_row())
        return row["observed_state"] == "running" and row["ready"]

    try:
        _wait_for(_converged, timeout=180, interval=3, description="cell to converge to observed_state=running, ready=true")
    except AssertionError:
        if verification:
            print(_kubectl(k3s.name, ["describe", "pod", "cell-0", "--namespace", namespace], check=False).stdout)
            print(_kubectl(k3s.name, ["logs", "cell-0", "--namespace", namespace, "-c", "cell-init", "--previous"],
                           check=False).stdout)
        raise

    # D9: the key custodian, never cellctl, writes a cell's object-store key. This is the Secret the
    # custodian's identity writes for a new cell, in the one shape admission allows; its stringData
    # reaches admission as data, which is what the policy checks. Every backup and restore below
    # reads it, so a refusal here fails the whole scenario at its source.
    print("[3.10] scenario: the key custodian's identity writes the cell's object-store key Secret")
    _kubectl(k3s.name, ["create", "--filename=-", f"--as={CUSTODIAN_USERNAME}"], documents=[{
        "apiVersion": "v1", "kind": "Secret",
        "metadata": {"name": OBJECT_STORE_KEY_SECRET, "namespace": namespace},
        "type": "Opaque",
        "stringData": {OBJECT_STORE_KEY_ID_FIELD: MINIO_ACCESS_KEY, OBJECT_STORE_KEY_SECRET_FIELD: MINIO_SECRET_KEY},
    }])

    pvcs = json.loads(_kubectl(k3s.name, ["get", "pvc", "--namespace", namespace, "--output=json"]).stdout)["items"]
    assert len(pvcs) == 1
    assert pvcs[0]["status"]["phase"] == "Bound", pvcs[0]["status"]

    # Task 1.7: the real Node of the cell's pod, read through the cellctl identity's own node list.
    # The converging passes above ran without the labels the node role converges, so the custody
    # observation already says unknown. An extra pass here would be the first to see the cell
    # running and would start the nightly backup hold below early, so the labelled read rides on
    # that pass instead, which observes the live pod before it applies the hold.
    node_name = json.loads(_kubectl(k3s.name, ["get", "pod", "--namespace", namespace, "cell-0", "--output=json"]).stdout)[
        "spec"]["nodeName"]
    unlabelled = json.loads(asyncio.run(_row())["custody_observation"])
    assert (unlabelled["node_swap"], unlabelled["node_core_policy"]) == ("unknown", "unknown")

    pod_name = _pod_name()
    write_source = (
        "import urllib.request; "
        "urllib.request.urlopen(urllib.request.Request("
        "'http://127.0.0.1:8765/write', data=b'k3s-integration-canary', method='POST')).read()"
    )
    _exec_py(k3s.name, namespace, pod_name, write_source)
    print("[3.10] scenario: owner-only modes (0700/0600) under /data/host after first start")
    _assert_owner_only_modes_intact(pod_name)

    # === scenario: governed write persists across a pod kill (real
    # StatefulSet/PVC recreation, not cellctl's doing). ===

    print("[3.10] scenario: governed write persists across a pod kill")
    original_uid = json.loads(
        _kubectl(k3s.name, ["get", "pod", "--namespace", namespace, pod_name, "--output=json"]).stdout
    )["metadata"]["uid"]
    _kubectl(k3s.name, ["delete", "pod", "--namespace", namespace, pod_name])

    def _recreated() -> bool:
        current = _kubectl(k3s.name, ["get", "pod", "--namespace", namespace, pod_name, "--output=json"], check=False)
        if current.returncode != 0:
            return False
        return json.loads(current.stdout)["metadata"]["uid"] != original_uid

    _wait_for(_recreated, timeout=120, description="StatefulSet to recreate the killed pod with a new UID")
    _kubectl(k3s.name, ["wait", "--namespace", namespace, "--for=condition=Ready", "pod", "-l", "app.kubernetes.io/name=exomem-cell", "--timeout=120s"])
    recreated_pod_name = _pod_name()
    read_source = "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8765/read').read().decode())"
    read_result = _exec_py(k3s.name, namespace, recreated_pod_name, read_source).stdout.strip()
    assert read_result == "k3s-integration-canary", read_result
    print("[3.10] scenario: owner-only modes (0700/0600) under /data/host after pod replacement")
    _assert_owner_only_modes_intact(recreated_pod_name)
    if verification:
        _exec_py(k3s.name, namespace, recreated_pod_name,
                 "import random; from pathlib import Path; "
                 "Path('/data/host/verification.bin').write_bytes(random.Random(42).randbytes(4 * 1024 * 1024))")

    # === scenario: a nightly backup under a real backup hold, with a real
    # restic snapshot id recorded, and a desired-state flip to read_only
    # honored only once the hold ends. ===

    outage_pass_at = None
    outage_config = LIVE_CONFIG
    prepare_errors: list[ApiException] = []
    if verifier_outage:
        # Use the same Kyverno installation as the attestations suite. The cell above already serves
        # its current image, as it would when enabling the tier on a cluster with existing cells.
        assert HELM and broken_image
        tier = install_deploy_tier(
            k3s.name,
            HELM,
            [{"repository": repository, "builder": "example/standin"}, *release_pairs],
        )
        _wait_for_policies_to_type_check(k3s.name, "exomem-cell-job-image")
        probe_spec = CellManifestSpec(cell_id=cell_id, image=broken_image, replicas=0, read_only=False)
        probe_job = render_prepare_job(probe_spec, node=node_name, image=broken_image)
        stop_image_admission(tier, lambda: _cellctl_applies(tier, probe_job, dry_run=True), "jobs")

        try:
            cluster.probe_image_admission(namespace, RELEASE_CLOUD_IMAGE)
        except ApiException as error:
            probe_error = error
        else:
            raise AssertionError("the image admission probe succeeded while the verifier was down")
        probe_message = json.loads(probe_error.body or "{}").get("message", "")
        assert probe_error.status == 500 and "failed calling webhook" in probe_message, probe_error
        assert not _is_refusal(probe_error)

        observe_cells = cluster.observe_cells
        run_job = cluster.run_job

        def observe_disposable_pin(cells: dict[str, str]) -> dict[str, ClusterObservation | Exception]:
            observations = observe_cells(cells)
            observation = observations.get(cell_id)
            # The local-path stand-in binds this claim to the serving pod's node. Keep the nightly
            # backup path while supplying that placement to the prepare scheduler.
            if isinstance(observation, ClusterObservation):
                observations[cell_id] = replace(observation, pv_node=node_name)
            return observations

        def observe_api_refusal(manifest: dict) -> None:
            try:
                run_job(manifest)
            except ApiException as error:
                if manifest["metadata"].get("labels", {}).get(JOB_KIND_LABEL) == JOB_KIND_PREPARE:
                    prepare_errors.append(error)
                raise

        monkeypatch.setattr(cluster, "observe_cells", observe_disposable_pin)
        monkeypatch.setattr(cluster, "run_job", observe_api_refusal)
        # Prepare before the next window, leaving this pass free to start the due backup.
        outage_pass_at = datetime.now(UTC)
        next_hour = (outage_pass_at.hour + 1) % 24
        outage_config = replace(LIVE_CONFIG, upgrade_window=WindowConfig(
            enabled=True, lookback_days=1, min_coverage=0.5, default_hour_start=next_hour,
            default_hour_end=(next_hour + 1) % 24, idle_minutes=5, force_minutes=30,
        ))
        cluster.patch_statefulset_annotations(namespace, {
            UPGRADE_WINDOW_ANNOTATION: Window(next_hour, DEFAULT).annotation(),
            UPGRADE_WINDOW_AT_ANNOTATION: outage_pass_at.date().isoformat(),
        })
        asyncio.run(_exec_admin("UPDATE exomem_cloud_settings SET value=$1 WHERE key='cell_image'", json.dumps(broken_image)))

    print("[3.10] scenario: nightly backup hold begins; flip desired_state to read_only mid-hold")
    # Task 1.7: with swap active on the cell's node, the custody observation says so and
    # compliance reads unmet, never met.
    print("[1.7] scenario: the cell's node labels reach its custody observation")
    _kubectl(k3s.name, ["label", "node", node_name, f"{NODE_SWAP_LABEL}={NODE_SWAP_ACTIVE}",
                        f"{NODE_CORE_LABEL}={NODE_CORE_CONTROLLED}", "--overwrite"])
    try:
        asyncio.run(_pass(outage_pass_at, outage_config))  # last_backup_at IS NULL -> nightly-due fires now
        row = asyncio.run(_row())
        custody = json.loads(row["custody_observation"])
        assert (custody["node_swap"], custody["node_core_policy"], custody["compliance"]) == (
            NODE_SWAP_ACTIVE, NODE_CORE_CONTROLLED, "unmet")
    finally:
        _kubectl(k3s.name, ["label", "node", node_name, f"{NODE_SWAP_LABEL}-", f"{NODE_CORE_LABEL}-"])
    assert row["hold_kind"] == "backup", dict(row)
    if verifier_outage:
        (prepare_error,) = prepare_errors
        message = json.loads(prepare_error.body or "{}").get("message", "")
        assert prepare_error.status == 500 and "failed calling webhook" in message, prepare_error
        asyncio.run(_exec_admin("UPDATE exomem_cloud_settings SET value=$1 WHERE key='cell_image'", json.dumps(good_image)))
    asyncio.run(_exec_admin("UPDATE exomem_cloud_cells SET desired_state = 'read_only' WHERE cell_id = $1", cell_id))

    def _backup_hold_cleared_as_read_only() -> bool:
        asyncio.run(_pass())
        row = asyncio.run(_row())
        return row["hold_kind"] is None and row["observed_state"] == "read_only"

    try:
        _wait_for(_backup_hold_cleared_as_read_only, timeout=240, interval=2, description="backup hold to clear and resume as read_only")
    finally:
        _print_job_diagnostics(k3s.name, namespace, JOB_KIND_BACKUP)
    row = asyncio.run(_row())
    print(
        f"[3.10] backup hold cleared: hold_kind={row['hold_kind']!r} observed_state={row['observed_state']!r} "
        f"last_error_code={row['last_error_code']!r} last_backup_snapshot={row['last_backup_snapshot']!r}"
    )
    assert row["last_error_code"] is None, row["last_error_code"]
    snapshot_id = row["last_backup_snapshot"]
    assert snapshot_id and snapshot_id != "latest" and all(c in "0123456789abcdef" for c in snapshot_id), snapshot_id
    stateful_set = json.loads(_kubectl(k3s.name, ["get", "statefulset", "cell", "--namespace", namespace, "--output=json"]).stdout)
    env = {e["name"]: e.get("value") for e in stateful_set["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env.get("EXOMEM_CLOUD_READ_ONLY") == "1", env

    asyncio.run(_exec_admin("UPDATE exomem_cloud_cells SET desired_state = 'running' WHERE cell_id = $1", cell_id))
    _wait_for(
        lambda: _reconciled_to("running"),
        timeout=60, interval=2, description="cell to resume running before the upgrade scenarios",
    )

    if verifier_outage:
        _wait_for(_converged, timeout=90, interval=2, description="serving readiness after backup with Kyverno down")
        assert asyncio.run(_row())["last_backup_snapshot"] == snapshot_id

        controller = "deployment/kyverno-admission-controller"
        _kubectl(k3s.name, ["scale", controller, "-n", tier.namespace, "--replicas=1"])
        _kubectl(k3s.name, ["rollout", "status", controller, "-n", tier.namespace, "--timeout=180s"])

        deadline = time.monotonic() + 120
        while True:
            try:
                cluster.probe_image_admission(namespace, RELEASE_CLOUD_IMAGE)
                break
            except ApiException as error:
                if _is_refusal(error):
                    raise AssertionError(
                        f"the image admission probe was refused: status={error.status} reason={error.reason}"
                    ) from error
                if time.monotonic() >= deadline:
                    raise AssertionError(
                        "the attested StatefulSet image probe was not admitted after the verifier returned"
                    ) from error
                time.sleep(2)
        return

    if verification:
        from cellctl.restic_verification import VerificationConfig, VerificationReceipt

        config = VerificationConfig(cell_ids=(cell_id,), parts=2, deadline_seconds=60,
                                    interval=timedelta(seconds=1), retry=timedelta(seconds=1))
        cluster_config = replace(cluster_config, restic_verification=config)
        observed_backup = (row["last_backup_at"], snapshot_id)

        def assert_serving() -> None:
            current = asyncio.run(_row())
            assert (current["last_backup_at"], current["last_backup_snapshot"]) == observed_backup
            assert current["last_error_code"] is None
            assert current["observed_state"] == "running" and current["ready"]

        def observe_slice(part: int, outcome: str):
            started = time.monotonic()
            observed = None

            def read_receipt() -> bool:
                nonlocal observed
                asyncio.run(_pass())
                raw = cluster.observe(cell_id, namespace).statefulset_restic_verification
                observed = VerificationReceipt.parse(raw)
                assert_serving()
                return bool(observed and observed.part == part and observed.outcome == outcome)

            try:
                _wait_for(read_receipt, timeout=150, interval=1,
                          description=f"restic verification {part}/2 -> {outcome}")
            except AssertionError:
                _print_job_diagnostics(k3s.name, namespace, JOB_KIND_RESTIC_VERIFY)
                raise
            print(f"[restic verification] part {part}/2 {outcome}, "
                  f"observed after {time.monotonic() - started:.2f}s")
            return observed

        assert _run(["docker", "run", "--rm", good_tag, "restic", "version"]).stdout.startswith("restic 0.19.1 ")
        first = observe_slice(1, "success")
        assert first.next_part == 2 and first.job_uid and first.pod_uid and first.finished_at

        secret = json.loads(_kubectl(k3s.name, ["get", "secret", "cell-credentials", "--namespace", namespace,
                                               "--output=json"]).stdout)
        password = base64.b64decode(secret["data"]["backup-password"]).decode()
        repo = f"s3:http://{k3s.minio_ip}:443/{BUCKET_NAME}/cells/{cell_id}"

        def inspect_restic(*args: str) -> str:
            return _run(["docker", "run", "--rm", "--network", k3s.network,
                         "--env", f"AWS_ACCESS_KEY_ID={MINIO_ACCESS_KEY}",
                         "--env", f"AWS_SECRET_ACCESS_KEY={MINIO_SECRET_KEY}",
                         "--env", f"RESTIC_PASSWORD={password}",
                         "--env", f"RESTIC_REPOSITORY={repo}",
                         good_tag, "restic", "--no-cache", *args]).stdout

        packs = []
        for index_id in inspect_restic("list", "index").split():
            index = json.loads(inspect_restic("cat", "index", index_id))
            packs.extend(pack["id"] for pack in index["packs"]
                         if pack["blobs"] and all(blob["type"] == "data" for blob in pack["blobs"]))
        assert packs, "the synthetic backup must publish a data pack"
        data_pack = next((pack for pack in packs if int(pack[:2], 16) % 2 == 1), packs[0])
        failed_part = 1 + int(data_pack[:2], 16) % 2
        if failed_part == 1:
            assert observe_slice(2, "success").next_part == 1

        from botocore.config import Config

        storage = boto3.client("s3", endpoint_url=f"http://{k3s.minio_loopback}", region_name="us-east-1",
                               aws_access_key_id=MINIO_ACCESS_KEY, aws_secret_access_key=MINIO_SECRET_KEY,
                               config=Config(connect_timeout=5, read_timeout=15,
                                             retries={"total_max_attempts": 1}, s3={"addressing_style": "path"}))
        key = f"cells/{cell_id}/data/{data_pack[:2]}/{data_pack}"
        with closing(storage.get_object(Bucket=BUCKET_NAME, Key=key)["Body"]) as downloaded:
            exact = downloaded.read()
        assert hashlib.sha256(exact).hexdigest() == data_pack
        corrupted = bytes([exact[0] ^ 1]) + exact[1:]
        storage.put_object(Bucket=BUCKET_NAME, Key=key, Body=corrupted)
        try:
            failed = observe_slice(failed_part, "failed")
            assert failed.next_part == failed_part and failed.last_success_part != failed_part
        finally:
            storage.put_object(Bucket=BUCKET_NAME, Key=key, Body=exact)

        # Reconstruct the controller client and retry using only Kubernetes receipt state.
        cluster = ClusterClient(_sa_api_client(k3s, token=token))
        repaired = observe_slice(failed_part, "success")
        assert repaired.last_success_part == failed_part and repaired.next_part == 3 - failed_part
        assert repaired.job_uid != failed.job_uid
        assert cluster.observe(cell_id, namespace).statefulset_restic_verification
        print(f"[restic verification] retried the repaired {len(exact):,}-byte data pack; "
              f"receipt annotation {RESTIC_VERIFICATION_ANNOTATION}")
        return

    print("[3.10] scenario: explicit stop and resume preserve the volume and stored data")
    pvc_before = json.loads(
        _kubectl(k3s.name, ["get", "pvc", "cell-data", "--namespace", namespace, "--output=json"]).stdout
    )["metadata"]["uid"]
    # C1 fixes these desired states; the fixture owner supplies controller inputs.
    asyncio.run(_exec_admin("UPDATE exomem_cloud_cells SET desired_state = 'stopped' WHERE cell_id = $1", cell_id))
    _wait_for(
        lambda: _reconciled_to("stopped"),
        timeout=120, interval=2, description="the explicit stopped input to stop the runtime",
    )
    assert asyncio.run(_row())["ready"] is False
    runtime_pods = json.loads(
        _kubectl(k3s.name, ["get", "pods", "--namespace", namespace, f"--selector=!{JOB_KIND_LABEL}", "--output=json"]).stdout
    )["items"]
    assert not runtime_pods, runtime_pods
    asyncio.run(_exec_admin("UPDATE exomem_cloud_cells SET desired_state = 'running' WHERE cell_id = $1", cell_id))
    _wait_for(
        _converged, timeout=180, interval=2, description="the stopped cell to resume Ready",
    )
    resumed_pod = _pod_name()
    assert _exec_py(k3s.name, namespace, resumed_pod, read_source).stdout.strip() == "k3s-integration-canary"
    _assert_owner_only_modes_intact(resumed_pod)
    pvc_after = json.loads(
        _kubectl(k3s.name, ["get", "pvc", "cell-data", "--namespace", namespace, "--output=json"]).stdout
    )["metadata"]["uid"]
    assert pvc_after == pvc_before

    # === B1/H9 regression, at the live-cluster level: this row already
    # carries a `last_backup_snapshot` from the nightly backup above (this
    # is deliberate -- both this scenario and the outage scenario below
    # used to NULL it out first, which is exactly the condition that masked
    # B1/H9: a stale row-level nightly snapshot standing in for an upgrade
    # attempt's own pre-upgrade backup). A governed write made *after* that
    # nightly snapshot, and captured by no snapshot yet, must survive the
    # restore below -- it can only do so if the restore used a fresh
    # snapshot taken by this attempt's own pre-upgrade backup, never the
    # older nightly one this row already has on it. ===

    print("[3.10] scenario: governed write after the nightly backup, before the upgrade attempt")
    post_nightly_pod = _pod_name()
    post_nightly_payload = "k3s-post-nightly-write"
    post_nightly_write_source = (
        "import urllib.request; "
        "urllib.request.urlopen(urllib.request.Request("
        f"'http://127.0.0.1:8765/write', data=b'{post_nightly_payload}', method='POST')).read()"
    )
    _exec_py(k3s.name, namespace, post_nightly_pod, post_nightly_write_source)
    post_nightly_confirm = _exec_py(k3s.name, namespace, post_nightly_pod, read_source).stdout.strip()
    assert post_nightly_confirm == post_nightly_payload, post_nightly_confirm

    # === scenario: a forced canary failure restores the pre-upgrade
    # snapshot with --delete and returns to the previous (good) image. ===

    print("[3.10] scenario: upgrade to a never-ready canary forces a restore back to the previous image")
    previous_image = good_image
    asyncio.run(_exec_admin("INSERT INTO exomem_cloud_settings (key, value) VALUES ('cell_image', $1) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", json.dumps(broken_image)))

    _restore_check_count = 0

    def _restore_completed_back_to_previous() -> bool:
        nonlocal _restore_check_count
        _restore_check_count += 1
        asyncio.run(_pass())
        row = asyncio.run(_row())
        if _restore_check_count <= 3 or _restore_check_count % 10 == 0:
            sts = json.loads(
                _kubectl(k3s.name, ["get", "statefulset", "cell", "--namespace", namespace, "--output=json"], check=False).stdout or "{}"
            )
            sts_image = (sts.get("spec", {}).get("template", {}).get("spec", {}).get("containers") or [{}])[0].get("image")
            sts_replicas = sts.get("spec", {}).get("replicas")
            sts_hold = (sts.get("metadata", {}).get("annotations") or {}).get("exomem.io/hold")
            sts_hold_started = (sts.get("metadata", {}).get("annotations") or {}).get("exomem.io/hold-started-at")
            print(
                f"[3.10] trace #{_restore_check_count}: row hold_kind={row['hold_kind']!r} observed_state={row['observed_state']!r} "
                f"observed_image={row['observed_image']!r} last_backup_snapshot={row['last_backup_snapshot']!r} "
                f"hold_started_at={row['hold_started_at']!r} | sts image={sts_image!r} replicas={sts_replicas!r} "
                f"hold={sts_hold!r} hold_started={sts_hold_started!r}"
            )
        return row["hold_kind"] is None and row["observed_image"] == previous_image and row["ready"]

    try:
        _wait_for(
            _restore_completed_back_to_previous, timeout=360, interval=2,
            description="forced-canary-failure restore to return to the previous image",
        )
    finally:
        _print_job_diagnostics(k3s.name, namespace, JOB_KIND_BACKUP)
        _print_job_diagnostics(k3s.name, namespace, JOB_KIND_RESTORE)
        diag_row = asyncio.run(_row())
        print(
            f"[3.10] diagnostics: cell row now hold_kind={diag_row['hold_kind']!r} "
            f"observed_state={diag_row['observed_state']!r} observed_image={diag_row['observed_image']!r} "
            f"ready={diag_row['ready']!r} last_error_code={diag_row['last_error_code']!r}"
        )
    row = asyncio.run(_row())
    rollout_row = asyncio.run(_rollout_row())
    print(
        f"[3.10] canary-failure resolved: hold_kind={row['hold_kind']!r} observed_image={row['observed_image']!r} "
        f"ready={row['ready']!r} last_error_code={row['last_error_code']!r} last_backup_snapshot={row['last_backup_snapshot']!r} | "
        f"rollout paused={rollout_row['paused']!r} error_code={rollout_row['error_code']!r} held_cell_id={rollout_row['held_cell_id']!r}"
    )
    assert rollout_row["paused"] is True, dict(rollout_row)
    assert rollout_row["error_code"] == "UPGRADE_READINESS_TIMEOUT"
    assert rollout_row["held_cell_id"] == cell_id
    # D6 step 2: the attempt's pre-upgrade backup is a real backup, so it
    # also moved `last_backup_snapshot` on from the nightly snapshot. The
    # restore itself reads only the exomem.io/pre-upgrade-snapshot
    # annotation. The read-back below is the real proof: it can equal the
    # post-nightly write only if the restore used this attempt's own
    # snapshot (taken after that write), never the older nightly one.
    attempt_snapshot = row["last_backup_snapshot"]
    assert attempt_snapshot != snapshot_id, (attempt_snapshot, snapshot_id)
    assert len(attempt_snapshot) == 64 and all(c in "0123456789abcdef" for c in attempt_snapshot), attempt_snapshot

    restored_pod = _pod_name()
    read_after_restore = _exec_py(k3s.name, namespace, restored_pod, read_source).stdout.strip()
    assert read_after_restore == post_nightly_payload, read_after_restore
    print("[3.10] scenario: owner-only modes (0700/0600) under /data/host after the restore")
    _assert_owner_only_modes_intact(restored_pod)

    # Un-pause the rollout for the next upgrade attempt.
    asyncio.run(_exec_admin("UPDATE exomem_cloud_rollout SET paused = false, error_code = NULL, held_cell_id = NULL WHERE id = 1"))

    # === scenario: an object-storage outage during the pre-upgrade backup
    # gives BACKUP_FAILED, and the cell restarts on its current image. ===

    print("[3.10] scenario: object-storage outage during a pre-upgrade backup -> BACKUP_FAILED, restart on current image")
    _run(["docker", "stop", k3s.minio_name])
    try:
        # No last_backup_snapshot reset here either (B1/H9): this row still
        # carries the previous attempt's snapshot, and the outage must still
        # fail this attempt's own fresh backup regardless of what that
        # column holds.
        asyncio.run(_exec_admin("INSERT INTO exomem_cloud_settings (key, value) VALUES ('cell_image', $1) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", json.dumps(broken_image)))

        _outage_check_count = 0
        outage_hold_started_at = None
        outage_job_seen: dict | None = None
        outage_job_ran_seen = False
        outage_job_failed_seen = False

        def _backup_failed_and_restarted() -> bool:
            nonlocal _outage_check_count, outage_hold_started_at, outage_job_seen
            nonlocal outage_job_ran_seen, outage_job_failed_seen
            _outage_check_count += 1
            asyncio.run(_pass())
            row = asyncio.run(_row())
            if outage_hold_started_at is None and row["hold_kind"] == "upgrade":
                outage_hold_started_at = row["hold_started_at"]
            if row["hold_kind"] == "upgrade" and outage_hold_started_at is not None:
                # Read this hold's own backup Job while the hold still runs:
                # the BACKUP_FAILED exit deletes it before the cell restarts.
                job_name = hold_job_name(BACKUP_JOB_NAME, outage_hold_started_at.isoformat())
                found = _kubectl(k3s.name, ["get", "job", job_name, "--namespace", namespace, "--output=json"], check=False)
                if found.returncode == 0:
                    outage_job_seen = json.loads(found.stdout)
                    if outage_job_seen["status"].get("failed"):
                        outage_job_failed_seen = True
                    job_pods = json.loads(
                        _kubectl(
                            k3s.name,
                            ["get", "pods", "--namespace", namespace,
                             f"--selector=batch.kubernetes.io/job-name={job_name}", "--output=json"],
                        ).stdout
                    )["items"]
                    for job_pod in job_pods:
                        for status in (job_pod.get("status") or {}).get("containerStatuses") or []:
                            state = status.get("state") or {}
                            if state.get("running") or state.get("terminated"):
                                outage_job_ran_seen = True
                            if (state.get("terminated") or {}).get("exitCode", 0) != 0:
                                outage_job_failed_seen = True
            if _outage_check_count <= 3 or _outage_check_count % 10 == 0:
                print(
                    f"[3.10] outage-trace #{_outage_check_count}: hold_kind={row['hold_kind']!r} "
                    f"observed_state={row['observed_state']!r} observed_image={row['observed_image']!r} "
                    f"last_error_code={row['last_error_code']!r} hold_started_at={row['hold_started_at']!r}"
                )
            return row["hold_kind"] is None and row["last_error_code"] == "BACKUP_FAILED"

        # LIVE_CONFIG.backup_deadline is itself 180s; waiting exactly that
        # long left no margin for the pod-scale-down before hold_started_at
        # is even set, or for the per-pass kubectl/docker overhead, so the
        # test's own clock (which starts first) lost the race against
        # cellctl's deadline-driven transition almost every time.
        try:
            _wait_for(
                _backup_failed_and_restarted, timeout=280, interval=2,
                description="backup Job to fail against a stopped object store and restart the cell",
            )
        finally:
            _print_job_diagnostics(k3s.name, namespace, JOB_KIND_BACKUP)
            diag_row = asyncio.run(_row())
            print(
                f"[3.10] diagnostics: cell row now hold_kind={diag_row['hold_kind']!r} "
                f"observed_state={diag_row['observed_state']!r} last_error_code={diag_row['last_error_code']!r}"
            )
        row = asyncio.run(_row())
        assert row["observed_image"] == previous_image, "expected the cell to restart on its CURRENT image, not the failed upgrade target"

        # The BACKUP_FAILED came from this hold's own backup Job, which really
        # ran against the stopped object store -- not from a finished Job of
        # the canary scenario's hold reused under a shared name.
        assert outage_hold_started_at is not None, "the outage upgrade hold was never observed"
        outage_job_name = hold_job_name(BACKUP_JOB_NAME, outage_hold_started_at.isoformat())
        assert outage_job_seen is not None, f"the outage hold's own backup Job {outage_job_name} was never observed"
        print(f"[3.10] outage hold's own backup Job {outage_job_name}: status={outage_job_seen['status']!r}")
        assert not outage_job_seen["status"].get("succeeded"), outage_job_seen["status"]
        # ...and it actually ran against the stopped store: at least one
        # capture showed its own pod's restic container started. restic
        # retries an unreachable endpoint for longer than the live 180 s
        # backup deadline, so the hold ends on that deadline while the Job is
        # still active; status.failed only shows when it gave up first.
        print(f"[3.10] outage Job ran={outage_job_ran_seen} failed={outage_job_failed_seen}")
        assert outage_job_ran_seen, f"no capture of {outage_job_name} showed its container started: {outage_job_seen['status']!r}"
        # D4/D8: BACKUP_FAILED deletes the hold's backup Job before the cell
        # restarts, so the ResourceQuota never holds the restart back.
        gone = _kubectl(k3s.name, ["get", "job", outage_job_name, "--namespace", namespace], check=False)
        assert gone.returncode != 0 and "NotFound" in gone.stderr, gone.stderr
    finally:
        _run(["docker", "start", k3s.minio_name])
        _wait_for(
            lambda: _run(["docker", "exec", k3s.minio_name, "true"], check=False).returncode == 0,
            timeout=30, description="MinIO to be running again",
        )

    asyncio.run(_exec_admin("INSERT INTO exomem_cloud_settings (key, value) VALUES ('cell_image', $1) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", json.dumps(good_image)))
    _wait_for(
        lambda: _reconciled_to("running", "read_only"),
        timeout=60, interval=2, description="cell to settle after the outage scenario",
    )

    # === scenario: D4 per-object apply. The real API server refuses a bound
    # PVC's shrink (422); that refuses the PVC alone, and the StatefulSet,
    # which carries replicas and hold state, still gets its own apply. ===

    print("[3.10] scenario: a refused PVC shrink does not stop the StatefulSet's own apply")

    def _pvc_request() -> str:
        pvc = json.loads(_kubectl(k3s.name, ["get", "pvc", "cell-data", "--namespace", namespace, "--output=json"]).stdout)
        return pvc["spec"]["resources"]["requests"]["storage"]

    pvc_request_before = _pvc_request()
    asyncio.run(
        _exec_admin("UPDATE exomem_cloud_cells SET storage_gib = 1, desired_state = 'read_only' WHERE cell_id = $1", cell_id)
    )
    asyncio.run(_pass())
    refused_row = asyncio.run(_row())
    refused_statefulset = json.loads(
        _kubectl(k3s.name, ["get", "statefulset", "cell", "--namespace", namespace, "--output=json"]).stdout
    )
    assert refused_row["last_error_code"] == "MANIFEST_IMMUTABLE", dict(refused_row)
    assert refused_row["observed_generation"] != refused_row["generation"], dict(refused_row)
    assert refused_statefulset["metadata"]["annotations"][ROW_GENERATION_ANNOTATION] == str(refused_row["generation"])
    assert {"name": "EXOMEM_CLOUD_READ_ONLY", "value": "1"} in refused_statefulset["spec"]["template"]["spec"]["containers"][0]["env"]
    assert _pvc_request() == pvc_request_before
    asyncio.run(
        _exec_admin("UPDATE exomem_cloud_cells SET storage_gib = 10, desired_state = 'running' WHERE cell_id = $1", cell_id)
    )
    _wait_for(
        lambda: _reconciled_to("running") and asyncio.run(_row())["last_error_code"] is None,
        timeout=180, interval=2, description="cell to converge once the shrink is undone",
    )

    # === scenario: real ValidatingAdmissionPolicy denies an out-of-scope
    # cellctl write (wrong namespace shape, and a non-digest-pinned image). =

    print("[3.10] scenario: admission denies an out-of-scope namespace write")
    cellctl_username = "system:serviceaccount:exomem-cloud:cellctl"
    forged_namespace = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": "attacker-namespace",
            "labels": {
                "pod-security.kubernetes.io/enforce": "restricted",
                "pod-security.kubernetes.io/enforce-version": "v1.35",
                "pod-security.kubernetes.io/audit": "restricted",
                "pod-security.kubernetes.io/audit-version": "v1.35",
                "pod-security.kubernetes.io/warn": "restricted",
                "pod-security.kubernetes.io/warn-version": "v1.35",
            },
        },
    }
    # `apply` first GETs the existing object to compute a merge patch; even
    # though the RBAC gap is fixed now, `create` is still the right verb to
    # exercise here (it is what cellctl itself actually issues for a brand
    # new namespace), so this stays on `create --dry-run=server`.
    denied = _kubectl(
        k3s.name, ["create", "--dry-run=server", "--filename=-", f"--as={cellctl_username}"],
        documents=[forged_namespace], check=False,
    )
    assert denied.returncode != 0
    assert "cellctl may write only inside a cell namespace" in denied.stderr, denied.stderr

    print("[3.10] scenario: admission denies a non-digest-pinned image")
    stateful_set = json.loads(_kubectl(k3s.name, ["get", "statefulset", "cell", "--namespace", namespace, "--output=json"]).stdout)
    forged_statefulset = copy.deepcopy(stateful_set)
    forged_statefulset["spec"]["template"]["spec"]["containers"][0]["image"] = "docker.io/library/alpine:latest"
    denied_image = _kubectl(
        k3s.name, ["apply", "--dry-run=server", "--filename=-", f"--as={cellctl_username}"],
        documents=[forged_statefulset], check=False,
    )
    assert denied_image.returncode != 0
    assert "digest-pinned images from a configured cell repository" in denied_image.stderr, denied_image.stderr

    # NEW-1: projected sources are an allowlist, so a podCertificate source
    # (which a serviceAccountToken denylist let through) is denied, and so is
    # a CSI inline volume.
    forged_volumes = {
        "a projected serviceAccountToken volume": {
            "name": "token", "projected": {"sources": [{"serviceAccountToken": {"path": "token"}}]},
        },
        "a projected podCertificate volume": {
            "name": "certificate",
            "projected": {
                "sources": [
                    {
                        "podCertificate": {
                            "signerName": "example.com/signer",
                            "keyType": "ED25519",
                            "credentialBundlePath": "credentials.pem",
                        }
                    }
                ]
            },
        },
        "a CSI inline volume": {"name": "inline", "csi": {"driver": "secrets-store.csi.k8s.io"}},
    }
    for described, volume in forged_volumes.items():
        print(f"[3.10] scenario: admission denies {described}")
        forged_mount = copy.deepcopy(stateful_set)
        forged_mount["spec"]["template"]["spec"].setdefault("volumes", []).append(volume)
        denied_mount = _kubectl(
            k3s.name, ["apply", "--dry-run=server", "--filename=-", f"--as={cellctl_username}"],
            documents=[forged_mount], check=False,
        )
        assert denied_mount.returncode != 0, described
        assert "only the permitted projected volume sources" in denied_mount.stderr, (
            described, denied_mount.stderr
        )

    # Security MED-1: with a stolen cellctl token, a NetworkPolicy that
    # opens egress, a service-account-token Secret, a PVC off the encrypted
    # class, a widened quota, an ephemeral volume or a pod that picks its
    # node or runtime must all be denied, and so must deleting default-deny.
    def _live(kind: str, name: str) -> dict[str, Any]:
        live = json.loads(_kubectl(k3s.name, ["get", kind, name, "--namespace", namespace, "--output=json"]).stdout)
        return {
            "apiVersion": live["apiVersion"],
            "kind": live["kind"],
            "metadata": {"name": live["metadata"]["name"], "namespace": namespace},
            "spec": live["spec"],
        }

    forged_writes: dict[str, dict[str, Any]] = {}
    allow_all = _live("networkpolicy", "job-egress")
    allow_all["metadata"]["name"] = "allow-all"
    allow_all["spec"] = {"podSelector": {}, "policyTypes": ["Egress"], "egress": [{}]}
    forged_writes["an extra allow-all NetworkPolicy"] = allow_all
    open_default = _live("networkpolicy", "default-deny")
    open_default["spec"] = {"podSelector": {}, "policyTypes": ["Egress"], "egress": [{}]}
    forged_writes["default-deny rewritten to allow egress"] = open_default
    job_open = _live("networkpolicy", "job-egress")
    job_open["spec"]["egress"][0]["ports"] = [{"protocol": "TCP", "port": 5432}]
    forged_writes["job-egress widened to 5432"] = job_open
    ingress_from_all = _live("networkpolicy", "runtime-ingress")
    ingress_from_all["spec"]["ingress"][0]["from"] = [{"namespaceSelector": {}}]
    forged_writes["runtime-ingress from every namespace"] = ingress_from_all
    # cellctl derives every cell bearer: it may admit itself to the
    # health-only port, never to the cell port, and never admit another peer.
    rendered_ingress = _live("networkpolicy", "runtime-ingress")
    print("[3.10] scenario: admission admits the rendered gateway and cellctl health-port rules")
    assert [rule["ports"] for rule in rendered_ingress["spec"]["ingress"]] == [
        [{"protocol": "TCP", "port": 8765}], [{"protocol": "TCP", "port": 8766}]
    ]
    admitted_ingress = _kubectl(
        k3s.name, ["apply", "--dry-run=server", "--filename=-", f"--as={cellctl_username}"],
        documents=[rendered_ingress], check=False,
    )
    assert admitted_ingress.returncode == 0, admitted_ingress.stderr
    cellctl_on_cell_port = copy.deepcopy(rendered_ingress)
    cellctl_on_cell_port["spec"]["ingress"][1]["ports"] = [{"protocol": "TCP", "port": 8765}]
    forged_writes["runtime-ingress admitting cellctl to the cell port"] = cellctl_on_cell_port
    third_peer = copy.deepcopy(rendered_ingress)
    third_peer["spec"]["ingress"].append(copy.deepcopy(third_peer["spec"]["ingress"][1]))
    third_peer["spec"]["ingress"][2]["from"][0]["podSelector"]["matchLabels"] = {
        "app.kubernetes.io/name": "exomem-media-edge"
    }
    forged_writes["runtime-ingress admitting a third peer to the health port"] = third_peer
    forged_writes["a service-account-token Secret"] = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "stolen-token",
            "namespace": namespace,
            "annotations": {"kubernetes.io/service-account.name": "default"},
        },
        "type": "kubernetes.io/service-account-token",
    }
    # D9: the Secret that holds a cell's backup key is the custodian's alone to write.
    forged_writes["the key custodian's Secret, cell-object-store-key"] = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": OBJECT_STORE_KEY_SECRET, "namespace": namespace},
        "type": "Opaque",
        "stringData": {OBJECT_STORE_KEY_ID_FIELD: "forged", OBJECT_STORE_KEY_SECRET_FIELD: "forged"},
    }
    quota = _live("resourcequota", "cell-quota")
    quota["spec"]["hard"]["pods"] = "50"
    forged_writes["a quota with 50 pods"] = quota
    for described, mutate in {
        "an ephemeral volume": lambda pod: pod.setdefault("volumes", []).append(
            {
                "name": "eph",
                "ephemeral": {
                    "volumeClaimTemplate": {
                        "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}}}
                    }
                },
            }
        ),
        "a nodeName": lambda pod: pod.update(nodeName="elsewhere"),
        "a runtimeClassName": lambda pod: pod.update(runtimeClassName="runc"),
        "hostAliases": lambda pod: pod.update(hostAliases=[{"ip": "10.0.0.1", "hostnames": ["object-storage"]}]),
        "tolerations": lambda pod: pod.update(tolerations=[{"operator": "Exists"}]),
        "a nodeSelector": lambda pod: pod.update(nodeSelector={"node-role.kubernetes.io/control-plane": "true"}),
    }.items():
        forged_pod = copy.deepcopy(stateful_set)
        mutate(forged_pod["spec"]["template"]["spec"])
        forged_writes[f"a StatefulSet with {described}"] = forged_pod
    for described, document in forged_writes.items():
        print(f"[3.10] scenario: admission denies {described}")
        verb = "create" if document["kind"] == "Secret" else "apply"
        denied_write = _kubectl(
            k3s.name, [verb, "--dry-run=server", "--filename=-", f"--as={cellctl_username}"],
            documents=[document], check=False,
        )
        assert denied_write.returncode != 0, described
        assert "exomem-cellctl-scope" in denied_write.stderr, (described, denied_write.stderr)
    # Security MEDIUM (recheck): a fresh cell namespace has no NetworkPolicy
    # yet, so the isolation policy must keep any pod out of it until the
    # deny-all default-deny exists.
    print("[3.10] scenario: admission denies a Job in a fresh cell namespace with no default-deny")
    fresh_namespace = namespace_name(_cell_id())
    fresh = copy.deepcopy(forged_namespace)
    fresh["metadata"]["name"] = fresh_namespace
    # The scope policy requires the cell label, which is also what puts the
    # namespace inside the isolation policy's namespaceSelector.
    fresh["metadata"]["labels"]["exomem.io/cloud-cell"] = fresh_namespace.removeprefix("exo-cell-")
    _kubectl(k3s.name, ["create", "--filename=-", f"--as={cellctl_username}"], documents=[fresh])
    fresh_job = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": "probe", "namespace": fresh_namespace},
        "spec": {
            "template": {
                "spec": {
                    "restartPolicy": "Never",
                    "automountServiceAccountToken": False,
                    "containers": [
                        {"name": "probe", "image": good_image, "command": ["python3", "-c", "pass"]}
                    ],
                }
            }
        },
    }
    denied_fresh = _kubectl(
        k3s.name, ["create", "--dry-run=server", "--filename=-", f"--as={cellctl_username}"],
        documents=[fresh_job], check=False,
    )
    assert denied_fresh.returncode != 0
    assert "exomem-cellctl-isolation" in denied_fresh.stderr, denied_fresh.stderr
    print("[3.10] scenario: admission denies a StatefulSet in a fresh cell namespace with no default-deny")
    fresh_statefulset = {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": {"name": "cell", "namespace": fresh_namespace},
        "spec": copy.deepcopy(stateful_set["spec"]),
    }
    denied_fresh_statefulset = _kubectl(
        k3s.name, ["create", "--dry-run=server", "--filename=-", f"--as={cellctl_username}"],
        documents=[fresh_statefulset], check=False,
    )
    assert denied_fresh_statefulset.returncode != 0
    assert "exomem-cellctl-isolation" in denied_fresh_statefulset.stderr, denied_fresh_statefulset.stderr
    _kubectl(k3s.name, ["delete", "namespace", fresh_namespace, "--wait=false"])

    # Security LOW: an exo-cell-* namespace someone else made without the cell
    # label is outside the isolation selector, so cellctl may not run a pod there.
    print("[3.10] scenario: admission denies a Job in an unlabelled exo-cell namespace another party made")
    stray_namespace = namespace_name(_cell_id())
    stray = copy.deepcopy(forged_namespace)
    stray["metadata"]["name"] = stray_namespace
    _kubectl(k3s.name, ["create", "--filename=-"], documents=[stray])
    stray_job = copy.deepcopy(fresh_job)
    stray_job["metadata"]["namespace"] = stray_namespace
    denied_stray = _kubectl(
        k3s.name, ["create", "--dry-run=server", "--filename=-", f"--as={cellctl_username}"],
        documents=[stray_job], check=False,
    )
    assert denied_stray.returncode != 0
    assert "exomem.io/cloud-cell label names its own cell" in denied_stray.stderr, denied_stray.stderr
    _kubectl(k3s.name, ["delete", "namespace", stray_namespace, "--wait=false"])

    print("[3.10] scenario: admission denies deleting default-deny")
    denied_delete = _kubectl(
        k3s.name,
        ["delete", "networkpolicy", "default-deny", "--namespace", namespace, "--dry-run=server", f"--as={cellctl_username}"],
        check=False,
    )
    assert denied_delete.returncode != 0
    assert "exomem-cellctl-scope" in denied_delete.stderr, denied_delete.stderr

    # === D9 key custody: with a stolen cellctl token, a cell's object-store key can be neither
    # overwritten nor read back; with the custodian's token, nothing but that one Secret is writable. ===

    def _can_i(identity: str, *words: str) -> str:
        return _kubectl(k3s.name, ["auth", "can-i", *words, f"--as={identity}"], check=False).stdout.strip()

    print("[3.10] scenario: cellctl can neither patch nor read the cell's object-store key")
    # Server-side apply sends the PATCH without a prior GET, so the write reaches admission
    # even though RBAC already denies cellctl reading this Secret.
    forged_key = {
        "apiVersion": "v1", "kind": "Secret",
        "metadata": {"name": OBJECT_STORE_KEY_SECRET, "namespace": namespace},
        "stringData": {OBJECT_STORE_KEY_ID_FIELD: "forged"},
    }
    patched = _kubectl(
        k3s.name,
        ["apply", "--server-side", "--force-conflicts", "--field-manager=forged-cellctl", "--dry-run=server",
         "--filename=-", f"--as={cellctl_username}"],
        documents=[forged_key], check=False,
    )
    assert patched.returncode != 0
    assert "exomem-cellctl-scope" in patched.stderr, patched.stderr
    assert _can_i(cellctl_username, "get", f"secrets/{OBJECT_STORE_KEY_SECRET}", "--namespace", namespace) == "no"
    assert _can_i(cellctl_username, "list", "secrets", "--namespace", namespace) == "no"

    print("[3.10] scenario: the key custodian can read its own Secret name and write nothing but that Secret")
    assert _can_i(CUSTODIAN_USERNAME, "get", f"secrets/{OBJECT_STORE_KEY_SECRET}", "--namespace", namespace) == "yes"
    for verb, resource in (("get", "secrets/cell-credentials"), ("list", "secrets"), ("patch", "secrets"),
                           ("update", "secrets"), ("delete", "secrets"), ("create", "configmaps"),
                           ("create", "pods"), ("create", "namespaces")):
        assert _can_i(CUSTODIAN_USERNAME, verb, resource, "--namespace", namespace) == "no", (verb, resource)

    def _custodian_secret(name: str, secret_namespace: str, data: dict[str, str] | None = None) -> dict[str, Any]:
        return {
            "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": name, "namespace": secret_namespace},
            "stringData": data or {OBJECT_STORE_KEY_ID_FIELD: "forged", OBJECT_STORE_KEY_SECRET_FIELD: "forged"},
        }

    # RBAC lets the custodian create any Secret anywhere; admission is what narrows that to one name in cells.
    for described, document in {
        "the cell's cell-credentials Secret": _custodian_secret("cell-credentials", namespace),
        "another Secret name in a cell namespace": _custodian_secret("unrelated-key", namespace),
        "cell-object-store-key outside a cell namespace": _custodian_secret(OBJECT_STORE_KEY_SECRET, "exomem-cloud"),
        "cell-object-store-key with an extra field": _custodian_secret(OBJECT_STORE_KEY_SECRET, namespace, {
            OBJECT_STORE_KEY_ID_FIELD: "forged", OBJECT_STORE_KEY_SECRET_FIELD: "forged", "extra": "forged"}),
    }.items():
        print(f"[3.10] scenario: admission denies the key custodian writing {described}")
        denied_custodian = _kubectl(
            k3s.name, ["create", "--dry-run=server", "--filename=-", f"--as={CUSTODIAN_USERNAME}"],
            documents=[document], check=False,
        )
        assert denied_custodian.returncode != 0, described
        assert "exomem-key-custodian-scope" in denied_custodian.stderr, (described, denied_custodian.stderr)

    # automate-cell-storage-deletion D2: the purge gets a cell's namespace directly, reads the relayed grants
    # and records each finished purge, by create and then update, in its own ConfigMap and nowhere else.
    print("[3.10] scenario: the key custodian gets a namespace, reads the grants and writes only its done marks")
    assert _can_i(CUSTODIAN_USERNAME, "get", f"namespaces/{namespace}") == "yes"
    assert _can_i(CUSTODIAN_USERNAME, "get", "configmaps/exomem-cell-deletions", "--namespace", "exomem-cloud") == "yes"
    assert _can_i(CUSTODIAN_USERNAME, "get", "configmaps/exomem-media-edge-active-set",
                  "--namespace", "exomem-cloud") == "no"

    def _custodian_config_map(name: str, data: dict[str, str]) -> dict[str, Any]:
        return {"apiVersion": "v1", "kind": "ConfigMap",
                "metadata": {"name": name, "namespace": "exomem-key-custody"}, "data": data}

    done_marks = _custodian_config_map("exomem-key-custodian-purges", {"done.json": "[]"})
    _kubectl(k3s.name, ["create", "--filename=-", f"--as={CUSTODIAN_USERNAME}"], documents=[done_marks])
    done_marks["data"]["done.json"] = json.dumps([cell_id])
    _kubectl(k3s.name, ["replace", "--filename=-", f"--as={CUSTODIAN_USERNAME}"], documents=[done_marks])
    for described, (verb, document) in {
        "the chart's grant keys and hold list beside its done marks":
            ("create", _custodian_config_map("exomem-cell-deletion-policy", {"hold-cells.json": "[]"})),
        "its done marks with a second key":
            ("replace", _custodian_config_map("exomem-key-custodian-purges", {"done.json": "[]", "extra": "[]"})),
    }.items():
        print(f"[3.10] scenario: admission denies the key custodian writing {described}")
        denied_custodian = _kubectl(
            k3s.name, [verb, "--dry-run=server", "--filename=-", f"--as={CUSTODIAN_USERNAME}"],
            documents=[document], check=False,
        )
        assert denied_custodian.returncode != 0, described
        assert "exomem-key-custodian-scope" in denied_custodian.stderr, (described, denied_custodian.stderr)

    # === scenario: live NetworkPolicy enforcement (not just admission). ===

    print("[3.10] scenario: a second cell converges; cross-cell and DNS/egress denial, gateway-can-reach")
    cell_id_2 = _cell_id()
    namespace_2 = namespace_name(cell_id_2)
    tenant_id_2 = uuid.uuid4()
    asyncio.run(_exec_admin("INSERT INTO exomem_tenants (id) VALUES ($1)", tenant_id_2))
    asyncio.run(
        _exec_admin(
            "INSERT INTO exomem_cloud_cells (cell_id, tenant_id, desired_state, desired_image) VALUES ($1, $2, 'running', NULL)",
            cell_id_2,
            tenant_id_2,
        )
    )
    def _second_cell_pod_running() -> bool:
        asyncio.run(_pass())
        pods = json.loads(
            _kubectl(k3s.name, ["get", "pods", "--namespace", namespace_2, "--output=json"], check=False).stdout or "{}"
        ).get("items", [])
        return bool(pods) and pods[0].get("status", {}).get("phase") == "Running"

    _wait_for(_second_cell_pod_running, timeout=180, interval=3, description="second cell's pod to be Running")
    _kubectl(k3s.name, ["wait", "--namespace", namespace_2, "--for=condition=Ready", "pod", "-l", "app.kubernetes.io/name=exomem-cell", "--timeout=120s"])
    pod_2 = json.loads(_kubectl(k3s.name, ["get", "pods", "--namespace", namespace_2, "--output=json"]).stdout)["items"][0]["metadata"]["name"]
    cell_1_service_ip = json.loads(
        _kubectl(k3s.name, ["get", "service", "cell", "--namespace", namespace, "--output=json"]).stdout
    )["spec"]["clusterIP"]

    print("[3.10] scenario: a pod in the second cell's namespace cannot reach the first cell's Service")
    cross_cell_probe = (
        "import socket; s = socket.socket(); s.settimeout(3); "
        f"import sys; sys.exit(0) if s.connect_ex(('{cell_1_service_ip}', 8765)) == 0 else sys.exit(1)"
    )
    cross_cell_result = _exec_py(k3s.name, namespace_2, pod_2, cross_cell_probe, check=False)
    assert cross_cell_result.returncode != 0, "cross-cell connection unexpectedly succeeded"

    print("[3.10] scenario: the runtime pod cannot reach anything outbound, including DNS")
    dns_probe = "import socket; socket.setdefaulttimeout(3); socket.gethostbyname('kubernetes.default.svc.cluster.local')"
    dns_result = _exec_py(k3s.name, namespace_2, pod_2, dns_probe, check=False)
    assert dns_result.returncode != 0, "DNS resolution from a fully-egress-denied runtime pod unexpectedly succeeded"

    print("[3.10] scenario: a pod labelled as the gateway in exomem-cloud can reach the cell")
    gateway_pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": "gateway-probe",
            "namespace": "exomem-cloud",
            "labels": {"app.kubernetes.io/name": "exomem-cloud-gateway"},
        },
        "spec": {
            # exomem-cloud (cellctl.yaml) carries the same restricted
            # Pod Security labels as a cell namespace, so this ad-hoc probe
            # needs the same admission-satisfying securityContext the real
            # StatefulSet gets from manifests.py, not just a bare pod spec.
            "securityContext": {
                "runAsNonRoot": True,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "probe",
                    "image": good_image,
                    "command": ["python3", "-c", "import time; time.sleep(3600)"],
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "capabilities": {"drop": ["ALL"]},
                    },
                }
            ],
        },
    }
    _kubectl(k3s.name, ["apply", "--filename=-"], documents=[gateway_pod])
    _kubectl(k3s.name, ["wait", "--namespace", "exomem-cloud", "--for=condition=Ready", "pod/gateway-probe", "--timeout=60s"])
    gateway_probe_source = (
        "import socket; s = socket.socket(); s.settimeout(3); "
        f"import sys; sys.exit(0) if s.connect_ex(('{cell_1_service_ip}', 8765)) == 0 else sys.exit(1)"
    )
    gateway_result = _exec_py(k3s.name, "exomem-cloud", "gateway-probe", gateway_probe_source, check=False)
    assert gateway_result.returncode == 0, "the gateway-labelled pod could not reach the cell's Service on 8765"
    _kubectl(k3s.name, ["delete", "pod", "--namespace", "exomem-cloud", "gateway-probe", "--ignore-not-found"])

    # === scenario: deletion runs to completion with real namespace absence,
    # on top of the already-tested fake-backed absence proofs for backup
    # objects / B2 key, plus the D10 amendment's real PV-claimRef check. ===

    print("[3.10] scenario: deletion removes the real namespace and reaches observed_state=deleted")
    asyncio.run(_exec_admin("UPDATE exomem_cloud_cells SET desired_state = 'deleted' WHERE cell_id = $1", cell_id))

    def _deletion_progressed() -> bool:
        asyncio.run(_pass())
        row = asyncio.run(_row())
        return row["observed_state"] == "deleted"

    _wait_for(_deletion_progressed, timeout=180, interval=3, description="cell to reach observed_state=deleted")
    namespace_gone = _kubectl(k3s.name, ["get", "namespace", namespace], check=False)
    assert namespace_gone.returncode != 0, "expected the real cell namespace to have been deleted"

    _kubectl(k3s.name, ["delete", "namespace", namespace_2, "--ignore-not-found"])

    print("[3.10] all scenarios passed")


@pytest.mark.parametrize("placement_mode", ["dedicated", "selected", "all-shared"])
def test_dedicated_cell_admission_allows_only_own_exact_pair(k3s: K3sCluster, placement_mode: str) -> None:
    from cellctl.manifests import (
        CellManifestSpec,
        render_backup_job,
        render_namespace,
        render_network_policies,
        render_restore_job,
        render_statefulset,
    )

    selected_id, other_id = _cell_id(), _cell_id()
    placement = {}
    settings = ("--set-json", f'cellctl.dedicatedCellIds=["{selected_id}"]')
    if placement_mode != "dedicated":
        from dataclasses import asdict

        from cellctl.capacity import SharedWorkerPolicy
        from cellctl.manifests import ResourceSettings

        policy = SharedWorkerPolicy(mode=placement_mode, cell_ids=(selected_id,) if placement_mode == "selected" else (),
                                    profile="qualified-test", topology_key="topology.kubernetes.io/zone",
                                    topology_value="test-zone", occupancy=2,
                                    resources=ResourceSettings(cpu_request="1", memory_request="2Gi"), reserve_cpu="0", reserve_memory="0")
        _, placement = ClusterConfig(object_storage_bucket="test", shared_worker=policy).workload_for_cell(selected_id)
        values = asdict(policy)
        # The chart sets the budget once, in cellResources; cellctl copies it into these resources.
        del values["resources"]["passage_matrix_budget"]
        settings = ("--set-json", "cellctl.sharedWorker=" + json.dumps(values))
        if placement_mode == "all-shared":
            settings += ("--set-json", f'cellctl.dedicatedCellIds=["{other_id}"]')
    documents = _render_platform("templates/cellctl.yaml", settings=(
        *settings, "--set-json", _cell_repositories(STANDIN_REPOSITORY),
    ))
    _apply_server_side(k3s.name, [doc for doc in documents if doc["kind"] != "Deployment"])
    selected = CellManifestSpec(cell_id=selected_id, image=STANDIN_REPOSITORY + "@sha256:" + "a" * 64,
                                replicas=0, read_only=False, dedicated_node=placement_mode == "dedicated", placement=placement,
                                hold_started_at="2026-01-01T00:00:00+00:00")
    other = CellManifestSpec(cell_id=other_id, image=selected.image, replicas=0, read_only=False,
                            dedicated_node=placement_mode == "dedicated", placement=placement)
    for spec in (selected, other):
        _apply_server_side(k3s.name, [render_namespace(spec), *render_network_policies(spec)])

    def dry_run(document: dict):
        return _kubectl(k3s.name, ["create", "--dry-run=server", "--filename=-",
                                  "--as=system:serviceaccount:exomem-cloud:cellctl"],
                        documents=[document], check=False)

    def policy_ready():
        policy = json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy",
                                              "exomem-cellctl-scope", "-o=json"]).stdout)
        status = policy.get("status", {})
        if status.get("observedGeneration") != policy["metadata"]["generation"]:
            return False
        assert not status.get("typeChecking", {}).get("expressionWarnings"), status
        # Type-check status can precede enforcement of an updated policy.
        # Require both admission and named-policy denial before the assertions.
        if dry_run(render_statefulset(selected)).returncode != 0:
            return False
        refused = dry_run(render_statefulset(other))
        return refused.returncode != 0 and "exomem-cellctl-scope" in refused.stderr

    _wait_for(policy_ready, timeout=30, description="dedicated placement policy admission")
    refused_other = dry_run(render_statefulset(other))
    assert refused_other.returncode != 0 and "exomem-cellctl-scope" in refused_other.stderr, refused_other.stderr
    for document in (
        render_statefulset(selected),
        render_backup_job(selected, bucket_name="bucket", endpoint="https://s3.example"),
        render_restore_job(selected, bucket_name="bucket", endpoint="https://s3.example", snapshot_id="a" * 64),
    ):
        admitted = dry_run(document)
        assert admitted.returncode == 0, admitted.stderr
        absent = copy.deepcopy(document)
        absent["spec"]["template"]["spec"].pop("nodeSelector")
        absent["spec"]["template"]["spec"].pop("tolerations")
        assert dry_run(absent).returncode == 0

    for mutate in (
        lambda pod: pod["nodeSelector"].update({"extra": "value"}),
        lambda pod: pod["nodeSelector"].update({"exomem.io/dedicated-cell" if placement_mode == "dedicated" else "exomem.io/shared-profile": other_id}),
        lambda pod: pod["tolerations"].append({"operator": "Exists"}),
        lambda pod: pod["tolerations"][0].update(value=other_id),
        lambda pod: pod["tolerations"][0].update(operator="Exists", value=""),
        lambda pod: pod.pop("tolerations"),
        lambda pod: pod.update(affinity={}),
        lambda pod: pod.update(nodeName=k3s.name),
    ):
        attack = render_statefulset(selected)
        mutate(attack["spec"]["template"]["spec"])
        denied = dry_run(attack)
        assert denied.returncode != 0 and "exomem-cellctl-scope" in denied.stderr, denied.stderr


# === Artifact transport: exact optional admission and a reviewer-only edge. ===


def test_artifact_broker_selected_cell_edge_and_admission(k3s: K3sCluster) -> None:
    from cellctl.manifests import CellManifestSpec, render_namespace, render_network_policies

    selected_id, other_id = _cell_id(), _cell_id()
    image = _import_image(k3s.name, _build_standin_image(IMAGE_DIR), repository=STANDIN_REPOSITORY)
    endpoint = "http://10.43.0.25:8767"
    settings = (
        "--set", "artifactBroker.enabled=true",
        "--set-string", f"artifactBroker.image={image}",
        "--set-string", f"artifactBroker.endpoint={endpoint}",
        "--set-json", f'artifactBroker.cellIds=["{selected_id}"]',
        "--set-json", _cell_repositories(STANDIN_REPOSITORY),
    )
    documents = _render_platform("templates/cellctl.yaml", "templates/artifact-broker.yaml", settings=settings)
    _apply_server_side(k3s.name, [doc for doc in documents if doc["kind"] != "Deployment"])
    broker_template = next(doc for doc in documents if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "exomem-artifact-broker")["spec"]["template"]
    broker_pod = {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": "artifact-broker-security-check", "namespace": "exomem-cloud", **broker_template["metadata"]},
        "spec": broker_template["spec"],
    }
    admitted_broker = _kubectl(k3s.name, ["create", "--dry-run=server", "--filename=-"], documents=[broker_pod], check=False)
    assert admitted_broker.returncode == 0, admitted_broker.stderr
    username = "system:serviceaccount:exomem-cloud:cellctl"

    def _type_checked() -> bool:
        policy = json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy", "exomem-cellctl-scope", "-o=json"]).stdout)
        status = policy.get("status", {})
        if status.get("observedGeneration") != policy["metadata"]["generation"]:
            return False
        assert not status.get("typeChecking", {}).get("expressionWarnings"), status
        return True

    _wait_for(_type_checked, timeout=30, description="artifact broker CEL to type-check")
    specs = [CellManifestSpec(cell_id=cell_id, image=image, replicas=1, read_only=False,
                             artifact_broker_url=endpoint if cell_id == selected_id else "")
             for cell_id in (selected_id, other_id)]
    for spec in specs:
        _apply_server_side(k3s.name, [render_namespace(spec)])
    policies = [policy for spec in specs for policy in render_network_policies(spec)]
    selected = next(p for p in policies if p["metadata"]["namespace"] == specs[0].namespace and p["metadata"]["name"] == "runtime-ingress")

    def _dry_run(policy: dict) -> subprocess.CompletedProcess[str]:
        return _kubectl(k3s.name, ["apply", "--dry-run=server", "--filename=-", f"--as={username}"],
                        documents=[policy], check=False)

    forged = copy.deepcopy(selected)
    forged["spec"]["egress"][0]["ports"][0]["port"] = 8768
    # An older policy also denies the forged request. Wait for the new allowlist.
    _wait_for(lambda: _dry_run(selected).returncode == 0, timeout=30,
              description="selected-cell artifact broker policy admission")
    allowed = _dry_run(selected)
    assert allowed.returncode == 0, allowed.stderr
    mutations = [forged]
    for selector, key, value in (
        ("namespaceSelector", "kubernetes.io/metadata.name", "kube-system"),
        ("podSelector", "app.kubernetes.io/name", "exomem-cloud-gateway"),
    ):
        changed = copy.deepcopy(selected)
        changed["spec"]["egress"][0]["to"][0][selector]["matchLabels"][key] = value
        mutations.append(changed)
    unselected = copy.deepcopy(selected)
    unselected["metadata"]["namespace"] = specs[1].namespace
    unselected["spec"]["podSelector"]["matchLabels"]["exomem.io/cell"] = other_id
    mutations.append(unselected)
    dns = copy.deepcopy(selected)
    dns["spec"]["egress"].append({"ports": [{"protocol": "UDP", "port": 53}]})
    mutations.append(dns)
    for policy in mutations:
        refused = _dry_run(policy)
        assert refused.returncode != 0 and "exomem-cellctl-scope" in refused.stderr, refused.stderr
    _apply_server_side(k3s.name, policies)

    server = (
        "import http.server, threading, time; "
        "[threading.Thread(target=http.server.ThreadingHTTPServer(('0.0.0.0', p), "
        "http.server.SimpleHTTPRequestHandler).serve_forever, daemon=True).start() "
        "for p in (8767, 8768)]; time.sleep(3600)"
    )
    broker = _probe_pod("artifact-broker-probe", "exomem-cloud", image,
                        labels={"app.kubernetes.io/name": "exomem-artifact-broker"},
                        command=["python3", "-c", server], port=8767)
    decoy = _probe_pod("artifact-decoy", specs[1].namespace, image,
                       labels={"app.kubernetes.io/name": "exomem-artifact-broker"},
                       command=["python3", "-c", server])
    decoy_allow = {
        "apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
        "metadata": {"name": "artifact-decoy-ingress", "namespace": specs[1].namespace},
        "spec": {"podSelector": {"matchLabels": decoy["metadata"]["labels"]}, "policyTypes": ["Ingress"], "ingress": [{}]},
    }
    clients = [_probe_pod("artifact-client", spec.namespace, image,
                          labels={"app.kubernetes.io/name": "exomem-cell", "exomem.io/cell": spec.cell_id}) for spec in specs]
    job = _probe_pod("artifact-job-client", specs[0].namespace, image,
                     labels={**clients[0]["metadata"]["labels"], "exomem.io/cell-job": "backup"})
    _apply_server_side(k3s.name, [broker, decoy, decoy_allow, *clients, job])
    _wait_pods_ready(k3s.name, "exomem-cloud", "artifact-broker-probe")
    for spec in specs:
        _wait_pods_ready(k3s.name, spec.namespace, "artifact-client")
    _wait_pods_ready(k3s.name, specs[0].namespace, "artifact-job-client")
    _wait_pods_ready(k3s.name, specs[1].namespace, "artifact-decoy")
    decoy_ip = _kubectl(k3s.name, ["get", "pod", "artifact-decoy", "-n", specs[1].namespace, "-o=jsonpath={.status.podIP}"]).stdout
    assert _tcp_probe(k3s.name, "exomem-cloud", "artifact-broker-probe", "127.0.0.1", 8768)
    _wait_for(lambda: _tcp_probe(k3s.name, specs[0].namespace, "artifact-client", "10.43.0.25", 8767),
              timeout=30, description="selected runtime to broker")
    for namespace, name, address, port in (
        (specs[1].namespace, "artifact-client", "10.43.0.25", 8767),
        (specs[0].namespace, "artifact-job-client", "10.43.0.25", 8767),
        (specs[0].namespace, "artifact-client", "10.43.0.25", 8768),
        (specs[0].namespace, "artifact-client", decoy_ip, 8767),
        (specs[0].namespace, "artifact-client", "1.1.1.1", 443),
        (specs[0].namespace, "artifact-client", "169.254.169.254", 80),
    ):
        assert not _tcp_probe(k3s.name, namespace, name, address, port), (namespace, name, address, port)
    dns_result = _exec_py(k3s.name, specs[0].namespace, "artifact-client",
                          "import socket; socket.setdefaulttimeout(3); socket.gethostbyname('kubernetes.default.svc.cluster.local')", check=False)
    assert dns_result.returncode != 0
    # The fleet switch gives the unlisted cell the same edge: its runtime reaches
    # the broker, and a Job pod in its namespace still does not.
    fleet = _render_platform("templates/cellctl.yaml", "templates/artifact-broker.yaml",
                             settings=(*settings, "--set", "artifactBroker.allCells=true"))
    _apply_server_side(k3s.name, [doc for doc in fleet if doc["kind"] != "Deployment"])
    unlisted = CellManifestSpec(cell_id=specs[1].cell_id, image=image, replicas=1, read_only=False,
                                artifact_broker_url=endpoint)
    _apply_server_side(k3s.name, list(render_network_policies(unlisted)))
    unlisted_job = _probe_pod("artifact-job-client", unlisted.namespace, image,
                              labels={**clients[1]["metadata"]["labels"], "exomem.io/cell-job": "backup"})
    _apply_server_side(k3s.name, [unlisted_job])
    _wait_pods_ready(k3s.name, unlisted.namespace, "artifact-job-client")
    _wait_for(lambda: _tcp_probe(k3s.name, unlisted.namespace, "artifact-client", "10.43.0.25", 8767),
              timeout=30, description="unlisted runtime to broker under the fleet switch")
    assert not _tcp_probe(k3s.name, unlisted.namespace, "artifact-job-client", "10.43.0.25", 8767)
    disabled = _render_platform("templates/cellctl.yaml")
    _apply_server_side(k3s.name, [doc for doc in disabled if doc["kind"] == "ValidatingAdmissionPolicy"])
    _wait_for(lambda: "exomem-cellctl-scope" in _dry_run(selected).stderr, timeout=30,
              description="disabled admission to refuse even the exact broker edge")


@pytest.mark.parametrize("all_cells", [True, False])
def test_artifact_broker_admission_for_an_unlisted_cell_follows_the_fleet_switch(
    k3s: K3sCluster, all_cells: bool,
) -> None:
    from cellctl.manifests import CellManifestSpec, render_namespace, render_network_policies

    listed_id, unlisted_id = _cell_id(), _cell_id()
    endpoint = "http://10.43.0.25:8767"
    image = STANDIN_REPOSITORY + "@sha256:" + "a" * 64
    documents = _render_platform("templates/cellctl.yaml", settings=(
        "--set", "artifactBroker.enabled=true",
        "--set-string", f"artifactBroker.image={image}",
        "--set-string", f"artifactBroker.endpoint={endpoint}",
        "--set-json", f'artifactBroker.cellIds=["{listed_id}"]',
        "--set", f"artifactBroker.allCells={str(all_cells).lower()}",
        "--set-json", _cell_repositories(STANDIN_REPOSITORY),
    ))
    _apply_server_side(k3s.name, [doc for doc in documents if doc["kind"] != "Deployment"])
    # cellctl renders the broker edge for a cell the switch selects, listed or not.
    specs = [CellManifestSpec(cell_id=cell_id, image=image, replicas=0, read_only=False,
                             artifact_broker_url=endpoint) for cell_id in (listed_id, unlisted_id)]
    exact = {}
    for spec in specs:
        _apply_server_side(k3s.name, [render_namespace(spec)])
        exact[spec.cell_id] = next(p for p in render_network_policies(spec)
                                   if p["metadata"]["name"] == "runtime-ingress")

    def dry_run(policy: dict) -> subprocess.CompletedProcess[str]:
        return _kubectl(k3s.name, ["apply", "--dry-run=server", "--filename=-",
                                  "--as=system:serviceaccount:exomem-cloud:cellctl"],
                        documents=[policy], check=False)

    def policy_settled() -> bool:
        policy = json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy",
                                              "exomem-cellctl-scope", "-o=json"]).stdout)
        status = policy.get("status", {})
        if status.get("observedGeneration") != policy["metadata"]["generation"]:
            return False
        assert not status.get("typeChecking", {}).get("expressionWarnings"), status
        # Type-check status can precede enforcement of an updated policy, and an earlier render on
        # the shared cluster may refuse the unlisted cell too. Wait until both cells get this
        # render's answers.
        return (dry_run(exact[listed_id]).returncode == 0
                and (dry_run(exact[unlisted_id]).returncode == 0) == all_cells)

    _wait_for(policy_settled, timeout=60, description="admission to follow the fleet switch")
    assert dry_run(exact[listed_id]).returncode == 0
    if not all_cells:
        refused = dry_run(exact[unlisted_id])
        assert "exomem-cellctl-scope" in refused.stderr, refused.stderr

    def wrong_port(policy: dict) -> None:
        policy["spec"]["egress"][0]["ports"][0]["port"] = 8768

    def wrong_peer(policy: dict) -> None:
        policy["spec"]["egress"][0]["to"][0]["podSelector"]["matchLabels"] = {
            "app.kubernetes.io/name": "exomem-cloud-gateway"}

    def extra_dns_rule(policy: dict) -> None:
        policy["spec"]["egress"].append({"ports": [{"protocol": "UDP", "port": 53}]})

    def public_destination(policy: dict) -> None:
        policy["spec"]["egress"][0]["to"] = [{"ipBlock": {"cidr": "0.0.0.0/0"}}]

    # The switch widens who gets the exact broker edge, never what the edge is.
    for cell_id in (listed_id, unlisted_id):
        for widen in (wrong_port, wrong_peer, extra_dns_rule, public_destination):
            attack = copy.deepcopy(exact[cell_id])
            widen(attack)
            denied = dry_run(attack)
            assert denied.returncode != 0 and "exomem-cellctl-scope" in denied.stderr, (
                all_cells, cell_id, widen.__name__, denied.stderr)


# === add-cloud-media-store D12: the media edge peer follows the namespace label. ===


def test_media_edge_peer_is_admitted_only_in_a_namespace_cellctl_labelled(k3s: K3sCluster) -> None:
    from cellctl.manifests import render_namespace, render_network_policies

    from .test_media_edge import _spec

    labelled_id, unlabelled_id = _cell_id(), _cell_id()
    image = STANDIN_REPOSITORY + "@sha256:" + "a" * 64
    endpoint = "http://10.43.0.30:8769"
    documents = _render_platform("templates/cellctl.yaml", settings=(
        "--set", "artifactBroker.enabled=true",
        "--set-string", f"artifactBroker.image={image}",
        "--set-string", "artifactBroker.endpoint=http://10.43.0.25:8767",
        "--set-json", f'artifactBroker.cellIds=["{labelled_id}"]',
        "--set", "mediaEdge.enabled=true",
        "--set-string", "mediaEdge.state.storageClassName=exomem-cloud-encrypted",
        "--set-string", f"mediaEdge.endpoint={endpoint}",
        "--set-string", "mediaEdge.bucket=media-bucket",
        "--set-string", "mediaEdge.bucketId=4a48fe8875c6214145260818",
        "--set-json", f'mediaEdge.cellIds=["{labelled_id}"]',
        "--set-json", _cell_repositories(STANDIN_REPOSITORY),
    ))
    _apply_server_side(k3s.name, [doc for doc in documents if doc["kind"] != "Deployment"])
    served = {cell_id: _spec(cell_id=cell_id, image=image, media_edge_url=endpoint)
              for cell_id in (labelled_id, unlabelled_id)}
    # The labelled namespace is rendered as a served cell's; the other as one the edge never served.
    _apply_server_side(k3s.name, [render_namespace(served[labelled_id]),
                                  render_namespace(_spec(cell_id=unlabelled_id, image=image, media_edge_url=""))])
    edge_policy = {cell_id: next(p for p in render_network_policies(spec) if p["metadata"]["name"] == "runtime-ingress")
                   for cell_id, spec in served.items()}
    assert any(port["port"] == 8769 for rule in edge_policy[labelled_id]["spec"]["egress"]
               for port in rule.get("ports", []))
    cellctl = "--as=system:serviceaccount:exomem-cloud:cellctl"

    def dry_run(policy: dict) -> subprocess.CompletedProcess[str]:
        return _kubectl(k3s.name, ["apply", "--dry-run=server", "--filename=-", cellctl],
                        documents=[policy], check=False)

    def policy_settled() -> bool:
        policy = json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy",
                                              "exomem-cellctl-scope", "-o=json"]).stdout)
        status = policy.get("status", {})
        if status.get("observedGeneration") != policy["metadata"]["generation"]:
            return False
        assert not status.get("typeChecking", {}).get("expressionWarnings"), status
        # An earlier test's policy refuses the edge peer everywhere; wait for this one to enforce.
        return dry_run(edge_policy[labelled_id]).returncode == 0

    _wait_for(policy_settled, timeout=60, description="admission to give the edge peer to a labelled namespace")
    refused = dry_run(edge_policy[unlabelled_id])
    assert refused.returncode != 0 and "exomem-cellctl-scope" in refused.stderr, refused.stderr

    # cellctl's own order within one render: the namespace with the label, then the policy, back to back
    # in one client. Admission reads the namespace as it now stands, so the policy is admitted.
    paired = _kubectl(k3s.name, ["apply", "--server-side", "--field-manager=cellctl", "--filename=-", cellctl],
                      documents=[render_namespace(served[unlabelled_id]), edge_policy[unlabelled_id]], check=False)
    assert paired.returncode == 0, paired.stderr

    # collect-released-media D3: a retained cell's namespace has no access label, and its backup Jobs still reach
    # the edge port to condemn. Admission gives job-egress exactly that third rule and nothing wider. The spec
    # takes the private ranges that this render hands cellctl, so admission judges only the edge rule.
    deployment = next(doc for doc in documents if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "cellctl")
    cellctl_env = {entry["name"]: entry.get("value")
                   for entry in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
    retained = _spec(cell_id=_cell_id(), image=image, media_edge_url="", media_collector_url=endpoint,
                     media_collector_credential="collector",
                     job_egress_except=tuple(cellctl_env["CELLCTL_JOB_EGRESS_EXCEPT"].split(",")))
    _apply_server_side(k3s.name, [render_namespace(retained)])
    collecting = next(p for p in render_network_policies(retained) if p["metadata"]["name"] == "job-egress")
    admitted = dry_run(collecting)
    assert admitted.returncode == 0, admitted.stderr

    def to_the_gateway(rule: dict) -> None:
        rule["to"][0]["podSelector"]["matchLabels"] = {"app.kubernetes.io/name": "exomem-cloud-gateway"}

    def on_another_port(rule: dict) -> None:
        rule["ports"][0]["port"] = 8768

    def to_anywhere(rule: dict) -> None:
        rule["to"] = [{"ipBlock": {"cidr": "0.0.0.0/0"}}]

    for widen in (to_the_gateway, on_another_port, to_anywhere):
        forged = copy.deepcopy(collecting)
        widen(forged["spec"]["egress"][2])
        denied = dry_run(forged)
        assert denied.returncode != 0 and "exomem-cellctl-scope" in denied.stderr, (widen.__name__, denied.stderr)
    fourth = copy.deepcopy(collecting)
    fourth["spec"]["egress"].append(copy.deepcopy(fourth["spec"]["egress"][2]))
    denied = dry_run(fourth)
    assert denied.returncode != 0 and "exomem-cellctl-scope" in denied.stderr, denied.stderr


@pytest.mark.parametrize("edge", [False, True], ids=["edge off", "edge on"])
def test_cellctl_may_write_only_the_deletion_grants_config_map_and_its_one_key(k3s: K3sCluster, edge: bool) -> None:
    """automate-cell-storage-deletion D1: admission rule 1's exception for the relayed deletion grants holds with
    the media edge on or off, and admits that one ConfigMap name and key alone. Each write is a create, which
    cellctl's Role grants for any ConfigMap name, so each refusal is admission's."""

    edge_settings = (
        "--set", "artifactBroker.enabled=true",
        "--set-string", f"artifactBroker.image={STANDIN_REPOSITORY}@sha256:{'a' * 64}",
        "--set-string", "artifactBroker.endpoint=http://10.43.0.25:8767",
        "--set-json", f'artifactBroker.cellIds=["{_cell_id()}"]',
        "--set", "mediaEdge.enabled=true",
        "--set-string", "mediaEdge.state.storageClassName=exomem-cloud-encrypted",
        "--set-string", "mediaEdge.endpoint=http://10.43.0.30:8769",
        "--set-string", "mediaEdge.bucket=media-bucket",
        "--set-string", "mediaEdge.bucketId=4a48fe8875c6214145260818",
        "--set-json", f'mediaEdge.cellIds=["{_cell_id()}"]',
    ) if edge else ()
    documents = _render_platform("templates/cellctl.yaml", settings=edge_settings)
    _apply_server_side(k3s.name, [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "exomem-cloud"}}])
    _apply_server_side(k3s.name, [doc for doc in documents if doc["kind"] != "Deployment"])

    def config_map(name: str, data: dict[str, str], **extra: object) -> dict[str, Any]:
        return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name, "namespace": "exomem-cloud"},
                "data": data, **extra}

    def created(manifest: dict[str, Any]) -> subprocess.CompletedProcess[str]:
        return _kubectl(k3s.name, ["create", "--dry-run=server", "--filename=-",
                                   "--as=system:serviceaccount:exomem-cloud:cellctl"], documents=[manifest], check=False)

    grants = config_map("exomem-cell-deletions", {"grants.json": "[]"})
    active_set = config_map("exomem-media-edge-active-set", {"active-set.json": "{}", "credential-epochs.json": "{}"})

    def policy_settled() -> bool:
        policy = json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy",
                                              "exomem-cellctl-scope", "-o=json"]).stdout)
        status = policy.get("status", {})
        if status.get("observedGeneration") != policy["metadata"]["generation"]:
            return False
        assert not status.get("typeChecking", {}).get("expressionWarnings"), status
        # Another test's render may still be in force; wait until the active set follows this one's switch.
        return created(grants).returncode == 0 and (created(active_set).returncode == 0) == edge

    _wait_for(policy_settled, timeout=60, description="admission to follow this render's media edge switch")
    for refused in (
        config_map("exomem-cell-deletions", {"grants.json": "[]", "other.json": "[]"}),
        config_map("exomem-cell-deletions", {"grants.json": "[]"}, binaryData={"grants.bin": "AA=="}),
        config_map("another-config-map", {"grants.json": "[]"}),
        *([] if edge else [active_set]),
    ):
        result = created(refused)
        assert result.returncode != 0 and "exomem-cellctl-scope" in result.stderr, (refused, result.stderr)


def test_export_steps_get_only_their_own_media_keys_and_egress(k3s: K3sCluster) -> None:
    """add-cloud-media-store D8: a stolen cellctl token must not give a media key to a
    pod with public egress, nor public egress to the pack. Each forged object is an
    admitted render with one change, so each refusal names the one rule it breaks."""
    from cellctl.capacity import GIB
    from cellctl.exports import PACK, PAUSE, UPLOAD, ExportRow, export_size
    from cellctl.manifests import (
        MEDIA_IDENTITY_KEY,
        MEDIA_NAME_KEY_KEY,
        render_export_job,
        render_export_staging_claim,
        render_namespace,
        render_network_policies,
        render_statefulset,
    )

    from .test_media_edge import _spec

    cell_id = _cell_id()
    image = STANDIN_REPOSITORY + "@sha256:" + "a" * 64
    endpoint = "http://10.43.0.30:8769"
    documents = _render_platform("templates/cellctl.yaml", settings=(
        "--set", "mediaEdge.enabled=true",
        "--set-string", "mediaEdge.state.storageClassName=exomem-cloud-encrypted",
        "--set-string", f"artifactBroker.image={image}",
        "--set-string", f"mediaEdge.endpoint={endpoint}",
        "--set-string", "mediaEdge.bucket=media-bucket",
        "--set-string", "mediaEdge.bucketId=4a48fe8875c6214145260818",
        "--set-json", f'mediaEdge.cellIds=["{cell_id}"]',
        "--set-json", _cell_repositories(STANDIN_REPOSITORY),
    ))
    _apply_server_side(k3s.name, [doc for doc in documents if doc["kind"] != "Deployment"])
    deployment = next(doc for doc in documents if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "cellctl")
    cellctl_env = {entry["name"]: entry.get("value")
                   for entry in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
    now = datetime.now(UTC)
    spec = _spec(cell_id=cell_id, image=image, media_edge_url=endpoint, media_collector_url=endpoint,
                 media_collector_credential="collector", hold_kind="export", hold_started_at=now.isoformat(),
                 storage_class="exomem-cloud-encrypted", storage_gib=10,
                 job_egress_except=tuple(cellctl_env["CELLCTL_JOB_EGRESS_EXCEPT"].split(",")))
    policies = {policy["metadata"]["name"]: policy for policy in render_network_policies(spec)}
    # The isolation policy admits a pod only beside the namespace's default-deny.
    _apply_server_side(k3s.name, [render_namespace(spec), *policies.values()])
    item = ExportRow(str(uuid.uuid4()), cell_id, "requested", now)
    jobs = {step: render_export_job(spec, item, step, deadline_seconds=600, size=export_size(GIB),
                                    part_urls=["https://storage.example/part"], media_mode="served")
            for step in (PAUSE, PACK, UPLOAD)}
    staging = render_export_staging_claim(spec, item, size_gib=13, storage_class="exomem-cloud-encrypted")
    runtime = render_statefulset(spec)
    cellctl = "--as=system:serviceaccount:exomem-cloud:cellctl"

    def dry_run(document: dict) -> subprocess.CompletedProcess[str]:
        verb = "apply" if document["kind"] == "NetworkPolicy" else "create"
        return _kubectl(k3s.name, [verb, "--dry-run=server", "--filename=-", cellctl], documents=[document], check=False)

    def policy_settled() -> bool:
        policy = json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy",
                                              "exomem-cellctl-scope", "-o=json"]).stdout)
        status = policy.get("status", {})
        if status.get("observedGeneration") != policy["metadata"]["generation"]:
            return False
        assert not status.get("typeChecking", {}).get("expressionWarnings"), status
        return dry_run(jobs[PACK]).returncode == 0

    _wait_for(policy_settled, timeout=60, description="admission to admit the export pack")
    for document in (*jobs.values(), staging, policies["job-egress"], runtime):
        admitted = dry_run(document)
        assert admitted.returncode == 0, (document["metadata"]["name"], admitted.stderr)

    def with_key(job: dict, key: str) -> dict:
        forged = copy.deepcopy(job)
        forged["spec"]["template"]["spec"].setdefault("volumes", []).append(
            {"name": "forged", "secret": {"secretName": "cell-credentials", "items": [{"key": key, "path": "key"}]}})
        return forged

    whole_secret = copy.deepcopy(jobs[UPLOAD])
    whole_secret["spec"]["template"]["spec"]["volumes"].append(
        {"name": "forged", "secret": {"secretName": "cell-credentials"}})
    relabelled_pack = copy.deepcopy(jobs[PACK])
    relabelled_pack["spec"]["template"]["metadata"]["labels"]["exomem.io/cell-job"] = "export"
    # job-egress selects any pod with a Job's label, so a runtime with one would hold its keys with public egress.
    labelled_runtime = copy.deepcopy(runtime)
    labelled_runtime["spec"]["template"]["metadata"]["labels"]["exomem.io/cell-job"] = "export"
    assert any(item["key"] == MEDIA_IDENTITY_KEY for volume in runtime["spec"]["template"]["spec"]["volumes"]
               for item in volume.get("secret", {}).get("items", []))
    public_pack = copy.deepcopy(policies["job-egress"])
    public_pack["spec"]["podSelector"]["matchExpressions"] = public_pack["spec"]["podSelector"]["matchExpressions"][:1]
    retained_staging = copy.deepcopy(staging)
    retained_staging["spec"]["storageClassName"] = "exomem-hcloud-encrypted-retain"
    upload_with_affinity = copy.deepcopy(jobs[UPLOAD])
    upload_with_affinity["spec"]["template"]["spec"]["affinity"] = copy.deepcopy(
        jobs[PACK]["spec"]["template"]["spec"]["affinity"])
    key_rule = "may give a media key of the cell Secret only to the runtime"
    for described, forged, rule in (
        ("the upload holding the media identity", with_key(jobs[UPLOAD], MEDIA_IDENTITY_KEY), key_rule),
        ("the pause holding the media identity", with_key(jobs[PAUSE], MEDIA_IDENTITY_KEY), key_rule),
        ("the pack holding the name key", with_key(jobs[PACK], MEDIA_NAME_KEY_KEY), key_rule),
        ("the upload mounting the whole cell Secret", whole_secret, key_rule),
        ("the pack relabelled into job-egress", relabelled_pack, key_rule),
        ("a runtime StatefulSet with a Job's label", labelled_runtime, key_rule),
        ("job-egress that selects the pack and the pause", public_pack, "for every Job but the export pause and pack"),
        ("a staging claim on the class that retains volumes", retained_staging, "on a configured cell class"),
        ("the upload with the pack's affinity", upload_with_affinity, "an export pack's to its own upload"),
    ):
        print(f"[5.5] scenario: admission denies {described}")
        denied = dry_run(forged)
        assert denied.returncode != 0 and rule in denied.stderr, (described, denied.stderr)


# === harden-exomem-cloud-operator-access: the edge, the Cloud issuer and cell
# connect admission, on the same disposable K3s cluster. ===

EDGE_NAMESPACE = "exomem-edge"
EDGE_RELEASE = "cellctl-k3s-edge"
VALIDATION_VALUES = yaml.safe_load((PLATFORM_CHART / "values.validation.yaml").read_text(encoding="utf-8"))
MCP_HOSTNAME = VALIDATION_VALUES["cloudGateway"]["hostname"]
INGRESS_SOURCE_VALUE = VALIDATION_VALUES["cloudGateway"]["trustedIngressSourceValue"]
TRAEFIK_CHART = next((PLATFORM_CHART / "charts").glob("traefik-*.tgz"))

# The real Substrate gateway is not part of this suite. This stand-in serves
# the chart's gateway port and echoes what reached it, so the test can see
# the route, the path and the trusted-ingress header Traefik set.
GATEWAY_STANDIN = """
import http.server, json
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"stand_in": "exomem-cloud-gateway", "path": self.path,
                           "headers": {k.lower(): v for k, v in self.headers.items()}}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
http.server.ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
"""

# A client outside the cluster, on the node's own port 443, with the MCP
# hostname as SNI and Host. It also sends a forged trusted-ingress header,
# which Traefik must overwrite.
PUBLIC_CLIENT = """
import http.client, json, socket, ssl, sys
host, address, path, header = sys.argv[1:5]
context = ssl.create_default_context()
context.check_hostname = False
context.verify_mode = ssl.CERT_NONE
class Connection(http.client.HTTPSConnection):
    def connect(self):
        self.sock = self._context.wrap_socket(socket.create_connection((address, 443), timeout=10), server_hostname=host)
connection = Connection(host, 443, context=context, timeout=10)
connection.request("GET", path, headers={header: "forged"})
response = connection.getresponse()
print(json.dumps({"status": response.status, "body": response.read().decode(errors="replace")}))
"""

RESTRICTED_POD_SECURITY = {
    "securityContext": {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}},
    "container": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
}


def _render_platform(
    *templates: str, settings: tuple[str, ...] = (), prefixes: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """The chart's documents from these template paths, and from every path under one of `prefixes` (a subchart's
    templates), in render order. A path the chart does not have contributes nothing, so the same fixture
    runs against an older chart and fails on behaviour, not on rendering."""

    rendered = _run(
        [
            HELM, "template", EDGE_RELEASE, str(PLATFORM_CHART),
            "--namespace", "exomem-platform",
            "--values", str(PLATFORM_CHART / "values.validation.yaml"),
            *settings,
        ]
    ).stdout
    documents = []
    for chunk in re.split(r"^---$", rendered, flags=re.MULTILINE):
        source = re.search(r"^# Source: [^/]+/(.+)$", chunk, flags=re.MULTILINE)
        document = yaml.safe_load(chunk)
        if source and (source.group(1) in templates or source.group(1).startswith(prefixes)) and isinstance(document, dict):
            documents.append(document)
    return documents


def _apply_server_side(k3s_name: str, documents: list[dict[str, Any]]) -> None:
    _kubectl(k3s_name, ["apply", "--server-side", "--force-conflicts", "--field-manager=edge-test", "--filename=-"], documents=documents)


# Task 4.9: the native rules of the deploy tier, as the chart renders them with `operatorDeploy.enabled=true`.
# Export proof needs only the native rules. The outage case also installs Kyverno with the admission suite's fixture.
DEPLOY_TIER_NATIVE_KINDS = ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding")


def _native_deploy_tier_rules(repositories: str) -> list[dict[str, Any]]:
    return [
        document
        for document in _render_platform(
            "templates/operator-deploy.yaml",
            settings=(
                "--set", "operatorDeploy.enabled=true",
                "--set", "operatorDeploy.sourceRepository=example/standin",
                "--set", "operatorDeploy.registryReadSecretName=registry-read",
                "--set-json", repositories,
            ),
        )
        if document["kind"] in DEPLOY_TIER_NATIVE_KINDS
    ]


def _derive_release_image(k3s: K3sCluster, base: str, work: Path) -> str:
    """A second digest of the same product: the base image and one LABEL layer, as the cloud rehearsal derives
    its next release. The import gives the cluster the image under a digest reference."""
    work.mkdir(parents=True, exist_ok=True)
    tag = f"cellctl-second-release:{uuid.uuid4().hex[:12]}"
    (work / "Dockerfile").write_text(f"FROM {base}\nLABEL io.exomem.test.release=second\n", encoding="utf-8")
    try:
        _run(["docker", "build", "--tag", tag, str(work)])
        return _import_image(k3s.name, tag, repository="cellctl-import.test/exomem-cell")
    finally:
        _run(["docker", "image", "rm", tag], check=False)


def _probe_pod(name: str, namespace: str, image: str, *, labels: dict[str, str] | None = None,
               command: list[str] | None = None, port: int | None = None) -> dict[str, Any]:
    container: dict[str, Any] = {
        "name": "probe",
        "image": image,
        "command": command or ["python3", "-c", "import time; time.sleep(3600)"],
        "securityContext": RESTRICTED_POD_SECURITY["container"],
    }
    if port is not None:
        container["ports"] = [{"name": "http", "containerPort": port}]
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": namespace, "labels": labels or {}},
        "spec": {
            "automountServiceAccountToken": False,
            "securityContext": RESTRICTED_POD_SECURITY["securityContext"],
            "containers": [container],
        },
    }


def _tcp_probe(k3s_name: str, namespace: str, pod: str, address: str, port: int) -> bool:
    source = (
        "import socket, sys; s = socket.socket(); s.settimeout(3); "
        f"sys.exit(0 if s.connect_ex(('{address}', {port})) == 0 else 1)"
    )
    return _exec_py(k3s_name, namespace, pod, source, check=False).returncode == 0


def _wait_pods_ready(k3s_name: str, namespace: str, *pods: str) -> None:
    for pod in pods:
        _kubectl(k3s_name, ["wait", "--namespace", namespace, "--for=condition=Ready", f"pod/{pod}", "--timeout=180s"])


def _container_ip(name: str) -> str:
    address = _run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name]).stdout.strip()
    assert address, f"container {name} has no IP"
    return address


@dataclass
class EdgePlatform:
    image: str
    cell_namespace: str
    gateway_service_ip: str
    # Where the render put Traefik and the Cloud Certificate, so every probe
    # below targets the identity the chart actually deploys.
    traefik_namespace: str
    traefik_account: str
    certificate_namespace: str
    # The API server's address after kube-proxy's DNAT: the node, on 6443.
    api_server_ip: str


@pytest.fixture(scope="module")
def edge_platform(k3s: K3sCluster, tmp_path_factory: pytest.TempPathFactory) -> EdgePlatform:
    """The chart's edge objects as rendered, over real Traefik on hostPort 443.

    Stand-ins, named here: the gateway is a stand-in pod behind the chart's
    own gateway Service and NetworkPolicy; the TLS Secret is a self-signed
    certificate in place of the one cert-manager would issue (cert-manager's
    CRDs are installed, its controller is not: ACME cannot run here).
    """

    work = tmp_path_factory.mktemp("edge")
    image = _import_image(k3s.name, _build_standin_image(IMAGE_DIR), repository=STANDIN_REPOSITORY)

    print("[edge] installing the Traefik and cert-manager CRDs the chart's objects need")
    traefik_crds = [doc for doc in yaml.safe_load_all(_run([HELM, "show", "crds", str(TRAEFIK_CHART)]).stdout) if isinstance(doc, dict)]
    cert_manager_crds = _render_platform(
        *(f"charts/cert-manager/templates/crd-cert-manager.io_{kind}.yaml"
          for kind in ("certificates", "certificaterequests", "clusterissuers", "issuers")),
    )
    _apply_server_side(k3s.name, traefik_crds + cert_manager_crds)
    for crd in traefik_crds + cert_manager_crds:
        _kubectl(k3s.name, ["wait", "--for=condition=Established", f"crd/{crd['metadata']['name']}", "--timeout=60s"])

    print("[edge] applying the chart's namespaces, Traefik, Cloud route and gateway policy")
    api_server_ip = _kubectl(
        k3s.name, ["get", "endpoints", "kubernetes", "--output=jsonpath={.subsets[0].addresses[0].ip}"]
    ).stdout.strip()
    assert api_server_ip, "the kubernetes Service has no endpoint"
    platform = _render_platform(
        "templates/namespaces.yaml",
        "templates/cloud-ingress.yaml",
        "templates/cloud-gateway.yaml",
        *(f"charts/traefik/templates/{template}" for template in (
            "rbac/serviceaccount.yaml", "rbac/role.yaml", "rbac/rolebinding.yaml",
            "rbac/clusterrole.yaml", "rbac/clusterrolebinding.yaml",
            "deployment.yaml", "service.yaml", "ingressclass.yaml",
        )),
        settings=("--set-json", f'edge.apiServerCidrs=["{api_server_ip}/32"]'),
    )
    # The gateway Deployment runs Substrate's image, replaced by a stand-in
    # below; cellctl.yaml contributes only exomem-cloud and its default-deny.
    platform = [doc for doc in platform if not (doc["kind"] == "Deployment" and doc["metadata"]["name"] == "exomem-cloud-gateway")]
    platform += [
        doc for doc in _render_platform("templates/cellctl.yaml")
        if doc["kind"] == "Namespace" or (doc["kind"] == "NetworkPolicy" and doc["metadata"]["name"] == "default-deny")
    ]
    order = {"Namespace": 0, "ServiceAccount": 1, "ClusterRole": 2, "Role": 2}
    platform.sort(key=lambda doc: order.get(doc["kind"], 10))
    _apply_server_side(k3s.name, platform)
    traefik = next(
        doc for doc in platform
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] == f"{EDGE_RELEASE}-traefik"
    )
    traefik_namespace = traefik["metadata"]["namespace"]
    traefik_account = f"system:serviceaccount:{traefik_namespace}:{traefik['spec']['template']['spec']['serviceAccountName']}"
    certificate_namespace = next(
        doc for doc in platform if doc["kind"] == "Certificate" and doc["metadata"]["name"] == "exomem-cloud-gateway"
    )["metadata"]["namespace"]

    _run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", f"/CN={MCP_HOSTNAME}", "-addext", f"subjectAltName=DNS:{MCP_HOSTNAME}",
         "-keyout", str(work / "tls.key"), "-out", str(work / "tls.crt")]
    )
    tls_secret = {
        "apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/tls",
        "metadata": {"name": "exomem-cloud-gateway-tls", "namespace": certificate_namespace},
        "data": {
            "tls.crt": base64.b64encode((work / "tls.crt").read_bytes()).decode(),
            "tls.key": base64.b64encode((work / "tls.key").read_bytes()).decode(),
        },
    }
    _apply_server_side(k3s.name, [tls_secret])

    gateway = _probe_pod(
        "gateway-standin", "exomem-cloud", image,
        labels={"app.kubernetes.io/name": "exomem-cloud-gateway"},
        command=["python3", "-c", GATEWAY_STANDIN], port=8080,
    )
    cell_namespace = namespace_name(_cell_id())
    _apply_server_side(k3s.name, [gateway, {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": cell_namespace}}])
    _wait_pods_ready(k3s.name, "exomem-cloud", "gateway-standin")
    _kubectl(k3s.name, ["rollout", "status", "--namespace", traefik_namespace, f"deployment/{EDGE_RELEASE}-traefik", "--timeout=300s"])
    service_ip = json.loads(
        _kubectl(k3s.name, ["get", "service", "exomem-cloud-gateway", "--namespace", "exomem-cloud", "--output=json"]).stdout
    )["spec"]["clusterIP"]
    return EdgePlatform(
        image=image, cell_namespace=cell_namespace, gateway_service_ip=service_ip,
        traefik_namespace=traefik_namespace, traefik_account=traefik_account, certificate_namespace=certificate_namespace,
        api_server_ip=api_server_ip,
    )


def _public_request(k3s: K3sCluster, path: str) -> tuple[int, str]:
    response = _run(
        ["docker", "run", "--rm", "--network", k3s.network, "python:3.12-alpine", "python3", "-c", PUBLIC_CLIENT,
         MCP_HOSTNAME, _container_ip(k3s.name), path, "x-exomem-ingress-source"]
    ).stdout
    parsed = json.loads(response)
    return parsed["status"], parsed["body"]


def test_the_edge_reads_no_key_and_still_reaches_the_gateway(k3s: K3sCluster, edge_platform: EdgePlatform) -> None:
    print(f"[edge] scenario: Traefik's ServiceAccount ({edge_platform.traefik_account}) is refused Secrets outside its namespace")
    account = edge_platform.traefik_account
    for namespace in ("exomem-cloud", "exomem-platform", edge_platform.cell_namespace):
        for verb in ("get", "list", "watch"):
            answer = _kubectl(
                k3s.name, ["auth", "can-i", verb, "secrets", "--namespace", namespace, f"--as={account}"], check=False,
            )
            print(f"[edge] can-i {verb} secrets -n {namespace} as Traefik: {answer.stdout.strip()}")
            assert answer.stdout.strip() == "no", (namespace, verb, answer.stdout, answer.stderr)
    cluster_wide = _kubectl(
        k3s.name, ["auth", "can-i", "list", "secrets", "--all-namespaces", f"--as={account}"], check=False,
    )
    assert cluster_wide.stdout.strip() == "no", cluster_wide.stdout
    own = _kubectl(
        k3s.name, ["auth", "can-i", "get", "secrets", "--namespace", edge_platform.traefik_namespace, f"--as={account}"], check=False,
    )
    assert own.stdout.strip() == "yes", "the identity probed above is not Traefik's"

    print("[edge] scenario: Traefik's namespace holds only the certificate Secret")
    assert edge_platform.certificate_namespace == edge_platform.traefik_namespace
    secrets = json.loads(
        _kubectl(k3s.name, ["get", "secrets", "--namespace", edge_platform.traefik_namespace, "--output=json"]).stdout
    )["items"]
    assert [secret["metadata"]["name"] for secret in secrets] == ["exomem-cloud-gateway-tls"]

    print("[edge] scenario: a request through the public route reaches the gateway")

    def _routed() -> bool:
        status, body = _public_request(k3s, "/mcp")
        assert status == 200, f"public /mcp returned HTTP {status}: {body[:1024]!r}"
        return True

    try:
        _wait_for(_routed, timeout=120, interval=3, description="Traefik to route the Cloud MCP path to the gateway")
    except AssertionError:
        try:
            for args in (
                ["logs", "--namespace", edge_platform.traefik_namespace,
                 f"deployment/{EDGE_RELEASE}-traefik", "--all-containers", "--tail=100"],
                ["get", "ingressroute", "exomem-cloud-gateway", "--namespace",
                 edge_platform.traefik_namespace, "--output=yaml"],
                ["get", "middlewares.traefik.io", "exomem-cloud-trusted-ingress", "--namespace",
                 edge_platform.traefik_namespace, "--output=yaml"],
                ["get", "middlewares.traefik.io", "--namespace", edge_platform.traefik_namespace,
                 f"--as={account}", "--output=yaml"],
                ["auth", "can-i", "watch", "middlewares.traefik.io", "--namespace",
                 edge_platform.traefik_namespace, f"--as={account}"],
                ["get", "service", "exomem-cloud-gateway", "--namespace",
                 edge_platform.traefik_namespace, "--output=yaml"],
                ["get", "service", "exomem-cloud-gateway", "--namespace", "exomem-cloud", "--output=wide"],
                ["get", "endpointslices", "--namespace", "exomem-cloud",
                 "--selector=kubernetes.io/service-name=exomem-cloud-gateway", "--output=wide"],
                ["get", "pod", "gateway-standin", "--namespace", "exomem-cloud", "--output=wide"],
            ):
                code, output = _kubectl_bounded(k3s.name, args, seconds=5)
                print(f"[edge] route diagnostics {args!r}: exit={code}\n{output}")
        except Exception as error:  # noqa: BLE001 - diagnostics must not replace the route failure
            print(f"[edge] route diagnostics failed: {error}")
        raise
    status, body = _public_request(k3s, "/mcp")
    assert status == 200, (status, body)
    echoed = json.loads(body)
    print(f"[edge] public /mcp -> {status}: path={echoed['path']} ingress-source-set={echoed['headers'].get('x-exomem-ingress-source') == INGRESS_SOURCE_VALUE}")
    assert echoed["stand_in"] == "exomem-cloud-gateway" and echoed["path"] == "/mcp"
    assert echoed["headers"]["x-exomem-ingress-source"] == INGRESS_SOURCE_VALUE
    assert echoed["headers"]["host"] == MCP_HOSTNAME
    unrouted, _ = _public_request(k3s, "/hosted/mcp")
    assert unrouted == 404, unrouted

    print("[edge] scenario: the edge is default-deny; Traefik-labelled egress reaches only the gateway, DNS and the API server")
    edge = edge_platform.traefik_namespace
    target = _probe_pod(
        "edge-egress-target", "exomem-platform", edge_platform.image,
        labels={"app.kubernetes.io/name": "edge-egress-target"},
        command=["python3", "-m", "http.server", "8080"], port=8080,
    )
    target_service = {
        "apiVersion": "v1", "kind": "Service",
        "metadata": {"name": "edge-egress-target", "namespace": "exomem-platform"},
        "spec": {"selector": {"app.kubernetes.io/name": "edge-egress-target"}, "ports": [{"port": 8080, "targetPort": 8080}]},
    }
    control = _probe_pod("edge-egress-control", "exomem-platform", edge_platform.image)
    edge_probe = _probe_pod("edge-egress-probe", edge, edge_platform.image, labels={"exomem.io/ingress": "traefik"})
    _apply_server_side(k3s.name, [target, target_service, control, edge_probe])
    _wait_pods_ready(k3s.name, "exomem-platform", "edge-egress-target", "edge-egress-control")
    _wait_pods_ready(k3s.name, edge, "edge-egress-probe")
    target_ip = json.loads(
        _kubectl(k3s.name, ["get", "service", "edge-egress-target", "--namespace", "exomem-platform", "--output=json"]).stdout
    )["spec"]["clusterIP"]
    api_service_ip = json.loads(_kubectl(k3s.name, ["get", "service", "kubernetes", "--output=json"]).stdout)["spec"]["clusterIP"]
    try:
        _wait_for(
            lambda: _tcp_probe(k3s.name, "exomem-platform", "edge-egress-control", target_ip, 8080),
            timeout=60, interval=2, description="a pod outside the edge to reach the target (else the refusal is vacuous)",
        )
    except AssertionError:
        print(_kubectl(k3s.name, ["logs", "--namespace", "exomem-platform", "edge-egress-target"], check=False).stdout)
        print(_kubectl(k3s.name, ["get", "endpoints", "edge-egress-target", "--namespace", "exomem-platform", "-o", "yaml"], check=False).stdout)
        raise
    # kube-router admits a new pod's traffic until it syncs the pod into its
    # sets, so wait for the refusal before asserting what stays open.
    _wait_for(
        lambda: not _tcp_probe(k3s.name, edge, "edge-egress-probe", target_ip, 8080),
        timeout=90, interval=3, description="the edge's default-deny to refuse a Service in exomem-platform",
    )
    reached = {
        "exomem-platform Service": _tcp_probe(k3s.name, edge, "edge-egress-probe", target_ip, 8080),
        "node kubelet 10250": _tcp_probe(k3s.name, edge, "edge-egress-probe", edge_platform.api_server_ip, 10250),
        "gateway 8080": _tcp_probe(k3s.name, edge, "edge-egress-probe", edge_platform.gateway_service_ip, 8080),
        "API server via its Service": _tcp_probe(k3s.name, edge, "edge-egress-probe", api_service_ip, 443),
    }
    dns = _exec_py(
        k3s.name, edge, "edge-egress-probe",
        "import socket; socket.setdefaulttimeout(3); print(socket.gethostbyname('kubernetes.default.svc.cluster.local'))",
        check=False,
    )
    print(f"[edge] from a Traefik-labelled edge pod: {reached}, DNS exit={dns.returncode}")
    assert reached == {
        "exomem-platform Service": False,
        "node kubelet 10250": False,
        "gateway 8080": True,
        "API server via its Service": True,
    }
    assert dns.returncode == 0, dns.stderr
    print("[edge] scenario: with the policy enforced, Traefik stays Ready (kubelet probes pass) and still serves /mcp")
    time.sleep(15)  # beyond one readiness period (10 s, failureThreshold 1)
    ready = _kubectl(
        k3s.name,
        ["get", "pods", "--namespace", edge, "--selector=app.kubernetes.io/name=traefik",
         "--output=jsonpath={.items[*].status.conditions[?(@.type=='Ready')].status}"],
    ).stdout.split()
    assert ready == ["True"], ready
    assert _public_request(k3s, "/mcp")[0] == 200
    for namespace, name in (("exomem-platform", "edge-egress-target"), ("exomem-platform", "edge-egress-control"), (edge, "edge-egress-probe")):
        _kubectl(k3s.name, ["delete", "pod", name, "--namespace", namespace, "--wait=false"])

    print("[edge] scenario: the gateway admits no pod but the edge's Traefik, not even a Traefik-labelled one elsewhere")
    impostors = [
        _probe_pod("old-edge-peer", "exomem-platform", edge_platform.image, labels={"exomem.io/ingress": "traefik"}),
        _probe_pod("unlabelled-edge-pod", edge_platform.traefik_namespace, edge_platform.image),
    ]
    _apply_server_side(k3s.name, impostors)
    for impostor in impostors:
        namespace, name = impostor["metadata"]["namespace"], impostor["metadata"]["name"]
        _wait_pods_ready(k3s.name, namespace, name)
        assert not _tcp_probe(k3s.name, namespace, name, edge_platform.gateway_service_ip, 8080), (namespace, name)
        _kubectl(k3s.name, ["delete", "pod", name, "--namespace", namespace, "--wait=false"])


def _certificate(kind: str, namespace: str, issuer_kind: str | None = "ClusterIssuer",
                 issuer: str = "exomem-cloud-dns01") -> dict[str, Any]:
    issuer_ref: dict[str, str] = {"name": issuer}
    if issuer_kind is not None:
        issuer_ref["kind"] = issuer_kind
    spec: dict[str, Any] = {"issuerRef": issuer_ref}
    if kind == "Certificate":
        spec |= {"secretName": "probe-tls", "dnsNames": [MCP_HOSTNAME]}
    else:
        spec |= {"request": base64.b64encode(b"not a real CSR; admission runs before any signer").decode()}
    return {"apiVersion": "cert-manager.io/v1", "kind": kind, "metadata": {"name": "issuer-scope-probe", "namespace": namespace}, "spec": spec}


def test_only_the_edge_namespace_may_name_the_cloud_cluster_issuer(k3s: K3sCluster, edge_platform: EdgePlatform) -> None:
    def _dry_run(document: dict[str, Any]) -> subprocess.CompletedProcess[str]:
        return _kubectl(k3s.name, ["create", "--dry-run=server", "--filename=-"], documents=[document], check=False)

    print("[edge] scenario: a Certificate naming the Cloud ClusterIssuer outside the edge namespace is refused")
    refused = _certificate("Certificate", "exomem-cloud")

    def _refused() -> bool:
        result = _dry_run(refused)
        return result.returncode != 0 and "exomem-cloud-issuer-scope" in result.stderr

    _wait_for(_refused, timeout=60, interval=2, description="exomem-cloud-issuer-scope to refuse a Certificate in exomem-cloud")
    print(f"[edge] refused: {_dry_run(refused).stderr.strip()}")
    explicit_group = _certificate("Certificate", "exomem-platform")
    explicit_group["spec"]["issuerRef"]["group"] = "cert-manager.io"
    for document in (_certificate("CertificateRequest", edge_platform.cell_namespace), explicit_group):
        result = _dry_run(document)
        assert result.returncode != 0 and "exomem-cloud-issuer-scope" in result.stderr, (document, result.stderr)

    print("[edge] scenario: the edge's own Certificate, and other issuers elsewhere, are admitted")
    for document in (
        _certificate("Certificate", EDGE_NAMESPACE),
        _certificate("CertificateRequest", EDGE_NAMESPACE),
        _certificate("Certificate", "exomem-cloud", issuer_kind="Issuer"),
        _certificate("Certificate", "exomem-cloud", issuer_kind=None),
        _certificate("Certificate", "exomem-cloud", issuer="some-other-issuer"),
    ):
        result = _dry_run(document)
        assert result.returncode == 0, (document, result.stderr)


# make-cloud-cells-operator-resistant D6 amendment (task 4.8): an opening's identity and binding.
# The chart holds no standing break-glass binding, so work in a cell or scratch namespace needs
# one RoleBinding of the break-glass role for one user named after that cell, which the chart's
# admission policy (operator-access.yaml) accepts only in that cell's namespaces. The chart's
# values name the group, the role, the TTL label and the user-name prefix once.
BREAK_GLASS_VALUES = yaml.safe_load((PLATFORM_CHART / "values.yaml").read_text(encoding="utf-8"))["breakGlass"]
CELL_OR_SCRATCH_NAMESPACE = re.compile(r"exo-(?:cell-(?P<cell>[a-z2-7]{16})|scratch-(?P<scratch_cell>[a-z2-7]{16})-[0-9a-f]{8})")
BINDING_POLICY = "exomem-break-glass-binding"
OPENING_ID = "testopen"


def _opening_user(cell_id: str, opening_id: str = OPENING_ID) -> str:
    return f"{BREAK_GLASS_VALUES['commonNamePrefix']}:{cell_id}:{opening_id}"


def _opening_binding(
    namespace: str, user: str, *, ttl: str | None = "30m", name: str = "opening", role: str = BREAK_GLASS_VALUES["role"],
    subjects: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
        "metadata": {"name": name, "namespace": namespace,
                     "labels": {} if ttl is None else {BREAK_GLASS_VALUES["ttlLabel"]: ttl}},
        "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": role},
        "subjects": subjects or [{"kind": "User", "name": user, "apiGroup": "rbac.authorization.k8s.io"}],
    }


def _as_opening(user: str) -> list[str]:
    return [f"--as={user}", f"--as-group={BREAK_GLASS_VALUES['group']}"]


def _break_glass(k3s_name: str, namespace: str) -> list[str]:
    """kubectl's identity flags for work in `namespace`. A cell or scratch namespace is reached as
    an opening, whose one binding this creates through the chart's own admission policy when it is
    not there yet. Every other namespace lies outside the connect guard and is reached as the
    cluster's admin."""

    match = CELL_OR_SCRATCH_NAMESPACE.fullmatch(namespace)
    if match is None:
        return []
    user = _opening_user(match["cell"] or match["scratch_cell"])
    created = _kubectl(k3s_name, ["create", "--filename=-"], documents=[_opening_binding(namespace, user, ttl="55m")], check=False)
    assert created.returncode == 0 or "already exists" in created.stderr, created.stderr
    return _as_opening(user)


# harden-exomem-cloud-operator-access tasks 2.2 and 2.3: the chart's D5
# ValidatingAdmissionPolicy (operator-access.yaml, applied by k3s)
# on the CONNECT operations it matches. It shipped because this probe showed
# the API server enforcing it; a failure here means D4 must stand alone.


def _kubectl_bounded(k3s_name: str, args: list[str], *, seconds: int = 20) -> tuple[int | None, str]:
    """Runs kubectl inside the node; None means it was still running (admitted
    and streaming) when the bound expired."""

    try:
        result = subprocess.run(
            ["docker", "exec", k3s_name, "timeout", "--signal=KILL", str(seconds), "kubectl", *args],
            cwd=REPO_ROOT, capture_output=True, text=True, check=False, timeout=seconds + 30,
        )
    except subprocess.TimeoutExpired:
        return None, "still running"
    if result.returncode in (124, 137):
        return None, (result.stdout + result.stderr).strip()
    return result.returncode, (result.stdout + result.stderr).strip()


def test_cell_connect_admission_is_enforced_for_every_identity_but_break_glass(
    k3s: K3sCluster, edge_platform: EdgePlatform,
) -> None:
    cell = edge_platform.cell_namespace
    other = "exomem-connect-probe"
    # The export runbook's scratch shape: exo-scratch-<cell id>-<8 hex>.
    scratch = f"exo-scratch-{cell.removeprefix('exo-cell-')}-{uuid.uuid4().hex[:8]}"
    for namespace in (other, scratch):
        _apply_server_side(k3s.name, [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": namespace}}])
    _apply_server_side(k3s.name, [_probe_pod("probe", namespace, edge_platform.image) for namespace in (cell, other, scratch)])
    for namespace in (cell, other, scratch):
        _wait_pods_ready(k3s.name, namespace, "probe")

    policy = json.loads(
        _kubectl(k3s.name, ["get", "validatingadmissionpolicy", "exomem-cell-connect-guard", "--output=json"]).stdout
    )
    print(f"[connect] the chart's D5 policy matches: {policy['spec']['matchConstraints']['resourceRules']}")

    def _denied_by_policy(outcome: tuple[int | None, str]) -> bool:
        code, output = outcome
        return code not in (None, 0) and "exomem-cell-connect-guard" in output

    exec_args = ["exec", "--namespace", cell, "probe", "--", "true"]
    _wait_for(lambda: _denied_by_policy(_kubectl_bounded(k3s.name, exec_args)), timeout=60, interval=2,
              description="the D5 policy to take effect on exec")

    probes = {
        "exec": exec_args,
        "attach": ["attach", "--namespace", cell, "probe", "--container=probe"],
        "port-forward": ["port-forward", "--namespace", cell, "pod/probe", "18765:8765"],
        "ephemeral container": ["debug", "--namespace", cell, "probe", f"--image={edge_platform.image}",
                                "--container=debugger", "--", "true"],
        "raw CONNECT exec": ["get", "--raw", f"/api/v1/namespaces/{cell}/pods/probe/exec?command=true&stdout=true"],
        "raw CONNECT attach": ["get", "--raw", f"/api/v1/namespaces/{cell}/pods/probe/attach?container=probe&stdout=true"],
        "raw CONNECT portforward": ["get", "--raw", f"/api/v1/namespaces/{cell}/pods/probe/portforward?ports=8765"],
    }
    print("[connect] observed as the K3s admin (system:masters), not break-glass:")
    for described, args in probes.items():
        outcome = _kubectl_bounded(k3s.name, args)
        print(f"[connect]   {described}: exit={outcome[0]} output={outcome[1]!r}")
        assert _denied_by_policy(outcome), (described, outcome)

    print("[connect] observed in an export scratch namespace, as the same admin:")
    for described, args in (
        ("exec", ["exec", "--namespace", scratch, "probe", "--", "true"]),
        ("raw CONNECT portforward", ["get", "--raw", f"/api/v1/namespaces/{scratch}/pods/probe/portforward?ports=8765"]),
    ):
        outcome = _kubectl_bounded(k3s.name, args)
        print(f"[connect]   {described} in {scratch}: exit={outcome[0]} output={outcome[1]!r}")
        assert _denied_by_policy(outcome), (described, outcome)

    print("[connect] observed outside a cell namespace, as the same admin:")
    outcome = _kubectl_bounded(k3s.name, ["exec", "--namespace", other, "probe", "--", "true"])
    print(f"[connect]   exec in {other}: exit={outcome[0]} output={outcome[1]!r}")
    assert outcome[0] == 0, outcome

    print("[connect] observed as an opening: the break-glass group and its one binding in the cell's namespaces:")
    opening = _break_glass(k3s.name, cell)
    scratch_opening = _break_glass(k3s.name, scratch)
    for described, args in (
        ("exec", [*opening, *exec_args]),
        ("exec in scratch", [*scratch_opening, "exec", "--namespace", scratch, "probe", "--", "true"]),
    ):
        outcome = _kubectl_bounded(k3s.name, args)
        print(f"[connect]   {described}: exit={outcome[0]} output={outcome[1]!r}")
        assert "exomem-cell-connect-guard" not in outcome[1], (described, outcome)
        assert outcome[0] == 0, (described, outcome)
    # The break-glass role grants neither of these, and RBAC refuses a request before admission sees it.
    for described, args in (
        ("ephemeral container", [*opening, *probes["ephemeral container"]]),
        ("raw CONNECT portforward", [*opening, *probes["raw CONNECT portforward"]]),
    ):
        outcome = _kubectl_bounded(k3s.name, args)
        print(f"[connect]   {described}: exit={outcome[0]} output={outcome[1]!r}")
        assert outcome[0] not in (None, 0) and "forbidden" in outcome[1].lower(), (described, outcome)
        assert "exomem-cell-connect-guard" not in outcome[1], (described, outcome)


@dataclass
class OpeningCluster:
    image: str
    cell_id: str
    namespace: str
    other_namespace: str  # another cell's
    scratch: str  # the first cell's export scratch namespace
    outside: str  # not a cell namespace


@pytest.fixture(scope="module")
def opening_cluster(k3s: K3sCluster) -> OpeningCluster:
    """Two cells' namespaces, one of them with a scratch namespace, and one namespace that is no cell's,
    each holding one running pod."""

    image = _import_image(k3s.name, _build_standin_image(IMAGE_DIR), repository=STANDIN_REPOSITORY)
    cell_id, other_id = _cell_id(), _cell_id()
    cluster = OpeningCluster(
        image=image, cell_id=cell_id, namespace=f"exo-cell-{cell_id}", other_namespace=f"exo-cell-{other_id}",
        scratch=f"exo-scratch-{cell_id}-{uuid.uuid4().hex[:8]}", outside="exomem-bg-outside",
    )
    namespaces = (cluster.namespace, cluster.other_namespace, cluster.scratch, cluster.outside)
    _apply_server_side(k3s.name, [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name}} for name in namespaces])
    _apply_server_side(k3s.name, [_probe_pod("probe", name, image) for name in namespaces])
    for name in namespaces:
        _wait_pods_ready(k3s.name, name, "probe")
    return cluster


def _create_binding(k3s_name: str, binding: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    return _kubectl(k3s_name, ["create", "--filename=-"], documents=[binding], check=False)


def _wait_for_binding_policy(k3s_name: str, namespace: str) -> None:
    """Admission takes a moment to enforce a policy that was just applied: a binding that no policy
    would accept, a group with no TTL, is refused only once it is."""

    probe = _opening_binding(namespace, "unused", ttl=None, name="policy-probe",
                             subjects=[{"kind": "Group", "name": BREAK_GLASS_VALUES["group"], "apiGroup": "rbac.authorization.k8s.io"}])

    def refused() -> bool:
        result = _create_binding(k3s_name, probe)
        if result.returncode == 0:
            _kubectl(k3s_name, ["delete", "rolebinding", "--namespace", namespace, "policy-probe"], check=False)
        return result.returncode != 0 and BINDING_POLICY in result.stderr

    _wait_for(refused, timeout=60, interval=2, description=f"the {BINDING_POLICY} policy to deny a group binding")


def test_admission_refuses_each_malformed_break_glass_binding_with_its_own_reason(
    k3s: K3sCluster, opening_cluster: OpeningCluster,
) -> None:
    cluster = opening_cluster
    role, group = BREAK_GLASS_VALUES["role"], BREAK_GLASS_VALUES["group"]
    _wait_for_binding_policy(k3s.name, cluster.namespace)
    user = _opening_user(cluster.cell_id)
    other_cell = cluster.other_namespace.removeprefix("exo-cell-")
    named_group = [{"kind": "Group", "name": group, "apiGroup": "rbac.authorization.k8s.io"}]
    refused = {
        "another cell's namespace": (
            _opening_binding(cluster.other_namespace, user),
            "belongs in the namespace of the cell that its user's name names"),
        "a namespace outside every cell": (
            _opening_binding(cluster.outside, user),
            "belongs in the namespace of the cell that its user's name names"),
        "a user named for another cell": (
            _opening_binding(cluster.namespace, _opening_user(other_cell)),
            "belongs in the namespace of the cell that its user's name names"),
        "the break-glass group as the subject": (
            _opening_binding(cluster.namespace, user, subjects=named_group),
            f"no binding may name the group {group}"),
        "another group as the subject": (
            _opening_binding(cluster.namespace, user, subjects=[
                {"kind": "Group", "name": "some-other-team", "apiGroup": "rbac.authorization.k8s.io"}]),
            "names exactly one subject, and that subject is a User, never a group"),
        "a service account as the subject": (
            _opening_binding(cluster.namespace, user, subjects=[
                {"kind": "ServiceAccount", "name": "default", "namespace": cluster.namespace}]),
            "names exactly one subject, and that subject is a User, never a group"),
        "two subjects": (
            _opening_binding(cluster.namespace, user, subjects=[
                {"kind": "User", "name": user, "apiGroup": "rbac.authorization.k8s.io"},
                {"kind": "User", "name": _opening_user(cluster.cell_id, "secondop"), "apiGroup": "rbac.authorization.k8s.io"}]),
            "names exactly one subject, and that subject is a User, never a group"),
        "a user that is no opening's name": (
            _opening_binding(cluster.namespace, "someone-else"),
            f"binds one user named {BREAK_GLASS_VALUES['commonNamePrefix']}:<cell id>:<opening id>"),
        "no TTL label": (
            _opening_binding(cluster.namespace, user, ttl=None),
            f"carries the label {BREAK_GLASS_VALUES['ttlLabel']}"),
        "a TTL that is not a duration": (
            _opening_binding(cluster.namespace, user, ttl="soon"),
            f"carries the label {BREAK_GLASS_VALUES['ttlLabel']}"),
        "a TTL one minute over the bound": (
            _opening_binding(cluster.namespace, user, ttl=f"{BREAK_GLASS_VALUES['maxTtlMinutes'] + 1}m"),
            f"allows at most {BREAK_GLASS_VALUES['maxTtlMinutes']} minutes"),
        "a TTL of an hour": (
            _opening_binding(cluster.namespace, user, ttl="1h"),
            f"allows at most {BREAK_GLASS_VALUES['maxTtlMinutes']} minutes"),
        "the group bound to another role": (
            _opening_binding(cluster.namespace, user, role="view", subjects=named_group, ttl=None),
            f"no binding may name the group {group}"),
    }
    for described, (binding, reason) in refused.items():
        result = _create_binding(k3s.name, binding)
        print(f"[binding] {described}: exit={result.returncode} {result.stderr.strip()!r}")
        assert result.returncode != 0, described
        assert BINDING_POLICY in result.stderr and reason in result.stderr, (described, result.stderr)

    # The mint takes its role from a ConfigMap. A binding of a wider role to an opening's user would
    # also outlive it, because the reaper and the overdue check end only bindings of the chart's role.
    for described, role_ref in (
        ("a break-glass user bound to admin", {"kind": "ClusterRole", "name": "admin"}),
        ("a break-glass user bound to edit", {"kind": "ClusterRole", "name": "edit"}),
        ("a break-glass user bound to a Role of the chart role's name", {"kind": "Role", "name": role}),
    ):
        binding = _opening_binding(cluster.namespace, user, name="wider-role")
        binding["roleRef"].update(role_ref)
        result = _kubectl(k3s.name, ["create", "--dry-run=server", "--filename=-"], documents=[binding], check=False)
        print(f"[binding] {described}: exit={result.returncode} {result.stderr.strip()!r}")
        assert result.returncode != 0 and BINDING_POLICY in result.stderr, (described, result.stderr)
        assert f"binds the ClusterRole {role} and no other role" in result.stderr, (described, result.stderr)

    # A finalizer would keep a binding in force after the reaper deletes it, and an UPDATE may not remove one.
    for described, metadata in (
        ("a binding created with a finalizer", {"finalizers": ["example.test/keep"]}),
        ("a binding created with an owner reference", {"ownerReferences": [{
            "apiVersion": "v1", "kind": "ConfigMap", "name": "anchor", "uid": "00000000-0000-0000-0000-000000000001"}]}),
    ):
        binding = _opening_binding(cluster.namespace, user, name="held-open")
        binding["metadata"].update(metadata)
        result = _kubectl(k3s.name, ["create", "--dry-run=server", "--filename=-"], documents=[binding], check=False)
        print(f"[binding] {described}: exit={result.returncode} {result.stderr.strip()!r}")
        assert result.returncode != 0 and BINDING_POLICY in result.stderr, (described, result.stderr)
        assert "created with no finalizer and no owner reference" in result.stderr, (described, result.stderr)

    cluster_wide = _kubectl(k3s.name, ["create", "--filename=-"], check=False, documents=[{
        "apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRoleBinding", "metadata": {"name": "opening-everywhere",
        "labels": {BREAK_GLASS_VALUES["ttlLabel"]: "30m"}},
        "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": role},
        "subjects": [{"kind": "User", "name": user, "apiGroup": "rbac.authorization.k8s.io"}]}])
    print(f"[binding] a cluster-wide binding: exit={cluster_wide.returncode} {cluster_wide.stderr.strip()!r}")
    assert cluster_wide.returncode != 0 and "belongs in the namespace of the cell" in cluster_wide.stderr, cluster_wide.stderr

    bound = f"{BREAK_GLASS_VALUES['maxTtlMinutes']}m"
    for described, namespace, ttl in (
        ("the cell's namespace at the bound", cluster.namespace, bound),
        ("the cell's scratch namespace in seconds", cluster.scratch, f"{BREAK_GLASS_VALUES['maxTtlMinutes'] * 60}s"),
    ):
        result = _create_binding(k3s.name, _opening_binding(namespace, user, ttl=ttl, name=f"accepted-{namespace[-8:]}"))
        print(f"[binding] {described}: exit={result.returncode} {result.stderr.strip()!r}")
        assert result.returncode == 0, (described, result.stderr)


def test_only_the_reaper_deletes_a_binding_and_an_update_can_only_shorten_it(
    k3s: K3sCluster, opening_cluster: OpeningCluster,
) -> None:
    cluster = opening_cluster
    _wait_for_binding_policy(k3s.name, cluster.namespace)
    cell_id, namespace = _new_cell_namespace(k3s.name, cluster.image, pod=False)
    user = _opening_user(cell_id, "updating")
    created = _create_binding(k3s.name, _opening_binding(namespace, user, ttl="45m", name="updating"))
    assert created.returncode == 0, created.stderr

    deleted = _kubectl(k3s.name, ["delete", "rolebinding", "--namespace", namespace, "updating"], check=False)
    print(f"[binding] the admin deleting an opening's binding: exit={deleted.returncode} {deleted.stderr.strip()!r}")
    assert deleted.returncode != 0 and BINDING_POLICY in deleted.stderr
    assert "only the break-glass reaper deletes an opening's binding" in deleted.stderr, deleted.stderr

    def relabel(ttl: str) -> subprocess.CompletedProcess[str]:
        return _kubectl(k3s.name, ["label", "rolebinding", "--namespace", namespace, "updating", "--overwrite",
                                   f"{BREAK_GLASS_VALUES['ttlLabel']}={ttl}"], check=False)

    wider = relabel("50m")
    print(f"[binding] widening the TTL: exit={wider.returncode} {wider.stderr.strip()!r}")
    assert wider.returncode != 0 and "changes in one way only, a shorter" in wider.stderr, wider.stderr
    other_subject = _kubectl(k3s.name, ["patch", "rolebinding", "--namespace", namespace, "updating", "--type=json", "--patch",
                                        json.dumps([{"op": "replace", "path": "/subjects/0/name", "value": _opening_user(cell_id, "someone2")}])],
                             check=False)
    print(f"[binding] changing the subject: exit={other_subject.returncode} {other_subject.stderr.strip()!r}")
    assert other_subject.returncode != 0 and "changes in one way only, a shorter" in other_subject.stderr, other_subject.stderr
    extra_label = _kubectl(k3s.name, ["label", "rolebinding", "--namespace", namespace, "updating", "extra=1"], check=False)
    assert extra_label.returncode != 0 and "changes in one way only, a shorter" in extra_label.stderr, extra_label.stderr
    shorter = relabel("40m")
    assert shorter.returncode == 0, shorter.stderr
    # Zero ends the opening on the reaper's next pass.
    assert relabel("0s").returncode == 0

    # A terminating namespace takes its bindings with it: only the namespace controller does that, and
    # admission lets it. The binding still carries a TTL of zero, so no reaper is needed or running.
    _kubectl(k3s.name, ["delete", "namespace", namespace, "--wait=false"])
    _wait_for(lambda: _kubectl(k3s.name, ["get", "namespace", namespace], check=False).returncode != 0,
              timeout=90, interval=2, description="the namespace and its binding to be removed")


def test_an_opening_execs_in_its_own_cell_and_does_nothing_else(
    k3s: K3sCluster, opening_cluster: OpeningCluster,
) -> None:
    cluster = opening_cluster
    _wait_for_binding_policy(k3s.name, cluster.namespace)
    user = _opening_user(cluster.cell_id, "working1")
    created = _create_binding(k3s.name, _opening_binding(cluster.namespace, user, ttl="45m", name="working"))
    assert created.returncode == 0, created.stderr
    # A cell's Secret holds keys that outlive the opening, so the opening may neither read nor list one.
    _kubectl(k3s.name, ["create", "secret", "generic", "cell-secret", "--namespace", cluster.namespace, "--from-literal=key=value"])
    opening = _as_opening(user)

    def as_opening(*args: str) -> subprocess.CompletedProcess[str]:
        return _kubectl(k3s.name, [*opening, *args], check=False)

    def forbidden(result: subprocess.CompletedProcess[str]) -> bool:
        return result.returncode != 0 and "forbidden" in result.stderr.lower() and "exomem-cell-connect-guard" not in result.stderr

    namespace = cluster.namespace
    _wait_for(lambda: as_opening("exec", "--namespace", namespace, "probe", "--", "true").returncode == 0,
              timeout=60, interval=2, description="the opening's binding to admit exec")
    # `kubectl exec` reads the pod before it opens the stream, so the role grants that one read.
    for described, args in (
        ("get a pod", ("get", "pod", "probe", "--namespace", namespace)),
        ("exec", ("exec", "--namespace", namespace, "probe", "--", "true")),
    ):
        result = as_opening(*args)
        print(f"[opening] {described}: exit={result.returncode} {result.stderr.strip()!r}")
        assert result.returncode == 0, (described, result.stderr)
    for described, args in (
        ("get a secret", ("get", "secret", "cell-secret", "--namespace", namespace)),
        ("list secrets", ("get", "secrets", "--namespace", namespace)),
        ("list pods", ("get", "pods", "--namespace", namespace)),
        ("list claims", ("get", "persistentvolumeclaims", "--namespace", namespace)),
        ("list jobs", ("get", "jobs", "--namespace", namespace)),
        ("list statefulsets", ("get", "statefulsets", "--namespace", namespace)),
        ("read logs", ("logs", "probe", "--namespace", namespace)),
        ("delete a pod", ("delete", "pod", "probe", "--namespace", namespace)),
        ("create a pod", ("run", "extra", "--namespace", namespace, f"--image={cluster.image}")),
        ("exec in another cell", ("exec", "--namespace", cluster.other_namespace, "probe", "--", "true")),
        ("get a secret in another cell", ("get", "secrets", "--namespace", cluster.other_namespace)),
        ("exec outside every cell", ("exec", "--namespace", cluster.outside, "probe", "--", "true")),
        ("list pods cluster-wide", ("get", "pods", "--all-namespaces")),
        ("create a binding", ("create", "rolebinding", "widen", "--namespace", namespace, "--clusterrole=cluster-admin", f"--user={user}")),
    ):
        result = as_opening(*args)
        print(f"[opening] {described}: exit={result.returncode} {result.stderr.strip()!r}")
        assert forbidden(result), (described, result.stderr)
    # The group alone, with no binding of any user, reaches nothing.
    alone = _kubectl(k3s.name, ["--as=unbound-user", f"--as-group={BREAK_GLASS_VALUES['group']}", "exec", "--namespace", namespace,
                                "probe", "--", "true"], check=False)
    assert forbidden(alone), alone.stderr


@pytest.fixture(scope="module")
def cellctl_image(k3s: K3sCluster, tmp_path_factory: pytest.TempPathFactory) -> str:
    """The production cellctl image, built from infra/cellctl as the chart's reaper runs it."""

    # The image runs as UID 1000 and takes its files' modes from the build contexts, so a builder with a
    # restrictive umask would build an image that cannot read its own code. Both contexts are staged
    # world-readable, with only what the Dockerfile copies.
    staged = tmp_path_factory.mktemp("cellctl-image")
    for source, target in (
        *((CELLCTL_ROOT / name, staged / "cellctl" / name) for name in ("Dockerfile", "pyproject.toml", "uv.lock", "src/cellctl")),
        (REPO_ROOT / "LICENSE", staged / "repository" / "LICENSE"),
        (REPO_ROOT / "infra/key-custodian/src/keycustodian", staged / "repository" / "infra/key-custodian/src/keycustodian"),
        (REPO_ROOT / "src/evermatter/vocabulary/packs/core/link-providers.yaml",
         staged / "repository" / "src/evermatter/vocabulary/packs/core/link-providers.yaml"),
    ):
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy(source, target)
    for path in staged.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    tag = f"cellctl-standin/exomem-cellctl:{uuid.uuid4().hex[:12]}"
    try:
        _run(["docker", "build", "--build-context", f"repository={staged / 'repository'}", "--tag", tag, str(staged / "cellctl")])
        return _import_image(k3s.name, tag, repository="cellctl-standin.test/exomem-cellctl")
    finally:
        _run(["docker", "image", "rm", tag], check=False)


def _new_cell_namespace(k3s_name: str, image: str, *, pod: bool = True) -> tuple[str, str]:
    cell_id = _cell_id()
    namespace = f"exo-cell-{cell_id}"
    _apply_server_side(k3s_name, [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": namespace}}])
    if pod:
        _apply_server_side(k3s_name, [_probe_pod("probe", namespace, image)])
        _wait_pods_ready(k3s_name, namespace, "probe")
    return cell_id, namespace


def _pod_uid(k3s_name: str, namespace: str, pod: str) -> str | None:
    result = _kubectl(k3s_name, ["get", "pod", "--namespace", namespace, pod, "--output=jsonpath={.metadata.uid}"], check=False)
    return result.stdout.strip() or None


def test_the_reaper_ends_an_expired_opening_with_its_sessions_and_leaves_a_live_one(
    k3s: K3sCluster, opening_cluster: OpeningCluster, cellctl_image: str,
) -> None:
    reaper = "exomem-break-glass-reaper"
    reaper_user = f"system:serviceaccount:exomem-cloud:{reaper}"
    ttl_label = BREAK_GLASS_VALUES["ttlLabel"]
    documents = _render_platform("templates/cellctl.yaml", "templates/break-glass-reaper.yaml",
                                 settings=("--set", f"cellctl.image={cellctl_image}"))
    documents = [doc for doc in documents if not (doc["kind"] == "Deployment" and doc["metadata"]["name"] == "cellctl")
                 and doc["metadata"].get("namespace") != "exomem-platform"]
    order = {"Namespace": 0, "ServiceAccount": 1, "ClusterRole": 2, "Role": 2}
    documents.sort(key=lambda doc: order.get(doc["kind"], 10))
    _wait_for_binding_policy(k3s.name, opening_cluster.namespace)
    session = None
    try:
        _apply_server_side(k3s.name, documents)
        _kubectl(k3s.name, ["rollout", "status", "--namespace", "exomem-cloud", f"deployment/{reaper}", "--timeout=180s"])

        # An opening with a session in progress, and a cell that has a live opening beside an expired one.
        ended_id, ended_namespace = _new_cell_namespace(k3s.name, opening_cluster.image)
        ended_user = _opening_user(ended_id)
        assert _create_binding(k3s.name, _opening_binding(ended_namespace, ended_user, ttl="55m", name="ended")).returncode == 0
        busy_id, busy_namespace = _new_cell_namespace(k3s.name, opening_cluster.image)
        for opening_id, name in (("firstone1", "expired"), ("secondone", "live")):
            created = _create_binding(k3s.name, _opening_binding(busy_namespace, _opening_user(busy_id, opening_id), ttl="55m", name=name))
            assert created.returncode == 0, created.stderr

        session = subprocess.Popen(
            ["docker", "exec", k3s.name, "kubectl", *_as_opening(ended_user), "exec", "--namespace", ended_namespace, "probe",
             "--", "sh", "-c", "echo up > /tmp/up; exec sleep 3600"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        _wait_for(lambda: _kubectl(k3s.name, [*_as_opening(ended_user), "exec", "--namespace", ended_namespace, "probe", "--",
                                              "test", "-f", "/tmp/up"], check=False).returncode == 0,
                  timeout=60, description="the opening's session to be running")
        assert session.poll() is None
        ended_uid, busy_uid = _pod_uid(k3s.name, ended_namespace, "probe"), _pod_uid(k3s.name, busy_namespace, "probe")
        assert ended_uid and busy_uid

        def execs_as(opening_id: str) -> subprocess.CompletedProcess[str]:
            return _kubectl(k3s.name, [*_as_opening(_opening_user(busy_id, opening_id)), "exec", "--namespace", busy_namespace,
                                       "probe", "--", "true"], check=False)

        # Both openings reach the cell while both bindings stand.
        _wait_for(lambda: execs_as("firstone1").returncode == 0 and execs_as("secondone").returncode == 0, timeout=60, interval=2,
                  description="both openings of the cell to exec")

        # Nothing has expired yet, so the reaper leaves both cells alone.
        time.sleep(35)
        assert _pod_uid(k3s.name, ended_namespace, "probe") == ended_uid and session.poll() is None

        for namespace, name in ((ended_namespace, "ended"), (busy_namespace, "expired")):
            shortened = _kubectl(k3s.name, ["label", "rolebinding", "--namespace", namespace, name, "--overwrite", f"{ttl_label}=0s"],
                                 check=False)
            assert shortened.returncode == 0, shortened.stderr

        def binding_gone(namespace: str, name: str) -> bool:
            return _kubectl(k3s.name, ["get", "rolebinding", "--namespace", namespace, name], check=False).returncode != 0

        _wait_for(lambda: binding_gone(busy_namespace, "expired"), timeout=120, interval=2,
                  description="the reaper to delete the expired binding beside a live one")
        assert _pod_uid(k3s.name, busy_namespace, "probe") == busy_uid, "the live opening's cell kept its pods"
        assert not binding_gone(busy_namespace, "live")
        # The earlier opening's certificate is still valid, but no binding names its user now: a later opening in
        # the same cell works and the earlier credential does not.
        earlier = execs_as("firstone1")
        print(f"[reaper] the earlier opening after its binding lapsed: exit={earlier.returncode} {earlier.stderr.strip()!r}")
        assert earlier.returncode != 0 and "forbidden" in earlier.stderr.lower(), earlier.stderr
        assert execs_as("secondone").returncode == 0
        _wait_for(lambda: binding_gone(ended_namespace, "ended"), timeout=120, interval=2,
                  description="the reaper to delete the last expired binding of a cell")
        # The pods go first, and with them the session: the binding's deletion alone would end none. A
        # pod leaves after its termination grace period, so both waits allow for it.
        _wait_for(lambda: _pod_uid(k3s.name, ended_namespace, "probe") is None, timeout=90,
                  description="the ended cell's pod to be gone")
        _wait_for(lambda: session.poll() is not None, timeout=60, description="the opening's exec session to end")
        print(f"[reaper] the session ended with exit {session.returncode}")

        print("[reaper] what the reaper identity may and may not do")
        as_reaper = ["--as", reaper_user]

        def reaper_denied(args: list[str], reason: str, *, policy: str) -> None:
            result = _kubectl(k3s.name, [*as_reaper, *args], check=False)
            print(f"[reaper]   {' '.join(args)}: exit={result.returncode} {result.stderr.strip()!r}")
            assert result.returncode != 0 and policy in result.stderr and reason in result.stderr, result.stderr

        scope = "exomem-break-glass-reaper-scope"
        # `kubectl delete pods --all` lists first and the reaper may not list pods, so the collection
        # delete the reaper really sends goes through --raw.
        outside_pods = ["delete", "--raw", f"/api/v1/namespaces/{opening_cluster.outside}/pods"]
        _wait_for(lambda: scope in _kubectl(k3s.name, [*as_reaper, *outside_pods], check=False).stderr,
                  timeout=60, interval=2, description="the reaper scope policy to take effect")
        reaper_denied(outside_pods, "may delete only bindings of", policy=scope)
        assert _pod_uid(k3s.name, opening_cluster.outside, "probe")
        other_binding = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
                         "metadata": {"name": "not-an-opening", "namespace": busy_namespace},
                         "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "view"},
                         "subjects": [{"kind": "ServiceAccount", "name": "default", "namespace": busy_namespace}]}
        _apply_server_side(k3s.name, [other_binding])
        reaper_denied(["delete", "rolebinding", "--namespace", busy_namespace, "not-an-opening"], "may delete only bindings of", policy=scope)
        for args in (["get", "secrets", "--all-namespaces"], ["get", "pods", "--namespace", busy_namespace],
                     ["delete", "pod", "--namespace", busy_namespace, "probe"], ["label", "rolebinding", "--namespace", busy_namespace,
                                                                                  "live", f"{ttl_label}=1m", "--overwrite"]):
            result = _kubectl(k3s.name, [*as_reaper, *args], check=False)
            print(f"[reaper]   {' '.join(args)}: exit={result.returncode} {result.stderr.strip()!r}")
            assert result.returncode != 0 and "forbidden" in result.stderr.lower(), (args, result.stderr)

        print("[reaper] what cellctl may do with the same bindings")
        cellctl_user = "system:serviceaccount:exomem-cloud:cellctl"
        can = lambda verb: _kubectl(k3s.name, ["auth", "can-i", verb, "rolebindings", "--all-namespaces", "--as", cellctl_user], check=False).stdout.strip()  # noqa: E731
        assert (can("list"), can("delete"), can("create"), can("update"), can("get")) == ("yes", "no", "no", "no", "no")
        listing = ClusterClient(_sa_api_client(k3s, token=_issue_sa_token(k3s, name="cellctl", namespace="exomem-cloud")))
        found = {(binding.namespace, binding.name): binding.ttl
                 for binding in listing.list_break_glass_bindings(BREAK_GLASS_VALUES["role"], ttl_label)}
        assert found[(busy_namespace, "live")] == "55m" and (busy_namespace, "not-an-opening") not in found, found
        assert (busy_namespace, "expired") not in found and (ended_namespace, "ended") not in found, found
    finally:
        if session is not None and session.poll() is None:
            session.kill()
        logs = _kubectl(k3s.name, ["logs", "--namespace", "exomem-cloud", f"deployment/{reaper}", "--tail=40"], check=False)
        print(f"[reaper] its log:\n{logs.stdout}{logs.stderr}")
        _kubectl(k3s.name, ["delete", "deployment", "--namespace", "exomem-cloud", reaper, "--ignore-not-found"], check=False)


def test_a_certificate_requested_for_a_year_lasts_at_most_the_signing_cap(k3s: K3sCluster, tmp_path: Path) -> None:
    """A break-glass certificate is bounded by the server, not by what its requester asks for."""

    key, request = tmp_path / "key.pem", tmp_path / "request.pem"
    user = _opening_user(_cell_id(), "yearlong")
    _run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", str(key)])
    _run(["openssl", "req", "-new", "-key", str(key), "-subj", f"/O={BREAK_GLASS_VALUES['group']}/CN={user}", "-out", str(request)])
    year = 365 * 24 * 3600
    document = {
        "apiVersion": "certificates.k8s.io/v1", "kind": "CertificateSigningRequest", "metadata": {"name": "year-long-request"},
        "spec": {"request": base64.b64encode(request.read_bytes()).decode(), "signerName": "kubernetes.io/kube-apiserver-client",
                 "expirationSeconds": year, "usages": ["digital signature", "client auth"]},
    }
    _kubectl(k3s.name, ["apply", "--filename=-"], documents=[document])
    _kubectl(k3s.name, ["certificate", "approve", "year-long-request"])
    issued = ""

    def certificate_ready() -> bool:
        nonlocal issued
        issued = _kubectl(k3s.name, ["get", "csr", "year-long-request", "--output=jsonpath={.status.certificate}"]).stdout
        return bool(issued)

    _wait_for(certificate_ready, timeout=60, interval=1, description="the signer to issue the certificate")
    enddate = _run(["openssl", "x509", "-noout", "-enddate"], input_text=base64.b64decode(issued).decode()).stdout.strip()
    not_after = datetime.strptime(enddate.removeprefix("notAfter="), "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
    remaining = (not_after - datetime.now(UTC)).total_seconds()
    print(f"[signing cap] asked for {year} s, cap {SIGNING_CAP}: {enddate} ({remaining:.0f} s from now)")
    # An hour, and the signer's few minutes of clock slack; a year would be 31536000.
    assert 0 < remaining <= 3600 + 120, enddate


# harden-exomem-cloud-operator-access task 2.4: the operator-access runbook's
# marked blocks, run as written against this cluster. `k3s kubectl` is shimmed
# to the host's kubectl, and the admin kubeconfig is this cluster's.
OPERATOR_RUNBOOK = REPO_ROOT / "docs/runbooks/cloud-operator-access.md"


def _runbook_block(marker: str) -> str:
    text = OPERATOR_RUNBOOK.read_text(encoding="utf-8")
    match = re.search(rf"<!-- rehearsed: {re.escape(marker)} -->\n```bash\n(.*?)\n```", text, flags=re.DOTALL)
    assert match, f"no rehearsed block {marker!r} in {OPERATOR_RUNBOOK}"
    return match.group(1)


def _deploy_break_glass_bound(k3s_name: str, cell_namespace: str, minutes: int) -> None:
    """Applies operator-access.yaml with this TTL bound, as a deployment that overrides
    breakGlass.maxTtlMinutes does, and waits until admission enforces it."""

    _kubectl(k3s_name, ["apply", "--filename=-"], documents=_render_platform(
        "templates/operator-access.yaml", settings=("--set", f"breakGlass.maxTtlMinutes={minutes}")))
    user = _opening_user(cell_namespace.removeprefix("exo-cell-"))
    over, at = (_opening_binding(cell_namespace, user, ttl=f"{ttl}m", name="bound-probe") for ttl in (minutes + 1, minutes))

    def enforced() -> bool:
        refused = _kubectl(k3s_name, ["create", "--dry-run=server", "--filename=-"], documents=[over], check=False)
        accepted = _kubectl(k3s_name, ["create", "--dry-run=server", "--filename=-"], documents=[at], check=False)
        return f"at most {minutes} minutes" in refused.stderr and accepted.returncode == 0

    _wait_for(enforced, timeout=60, interval=2, description=f"admission to enforce a {minutes}-minute TTL bound")


def test_the_operator_access_runbook_on_real_k3s(
    k3s: K3sCluster, edge_platform: EdgePlatform, tmp_path: Path,
) -> None:
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "k3s").write_text('#!/bin/sh\n[ "$1" = kubectl ] && shift\nexec kubectl "$@"\n', encoding="utf-8")
    (shim / "k3s").chmod(0o755)
    shared_memory = tmp_path / "shm"
    shared_memory.mkdir(mode=0o700)
    reader_kubeconfig = tmp_path / "reader.kubeconfig"
    audit_copy = tmp_path / "audit.log"
    environment = {
        **os.environ,
        "PATH": f"{shim}:{os.environ['PATH']}",
        "ADMIN_KUBECONFIG": str(k3s.kubeconfig),
        "READER_KUBECONFIG": str(reader_kubeconfig),
        "BREAK_GLASS_TMP": str(shared_memory),
        "AUDIT_LOG": str(audit_copy),
    }
    environment.pop("KUBECONFIG", None)

    def _bash(script: str, stdin: str | None = None, cwd: Path = tmp_path) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["bash", "-c", script], input=stdin, env=environment, cwd=cwd, capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, f"{script}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
        return result

    def _as(kubeconfig: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["kubectl", "--kubeconfig", str(kubeconfig), *args], env=environment, capture_output=True, text=True, check=False,
        )

    cell = edge_platform.cell_namespace
    cell_id = cell.removeprefix("exo-cell-")
    scratch = f"exo-scratch-{cell_id}-{'0' * 8}"
    environment["CELL_ID"], environment["SCRATCH"] = cell_id, scratch
    _apply_server_side(k3s.name, [
        _probe_pod("runbook-probe", cell, edge_platform.image),
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": scratch}},
        _probe_pod("scratch-probe", scratch, edge_platform.image),
    ])
    _wait_pods_ready(k3s.name, cell, "runbook-probe")
    _wait_pods_ready(k3s.name, scratch, "scratch-probe")

    print("[runbook] issue the routine reader from the chart's template")
    template = (REPO_ROOT / "infra/helm/platform/templates/routine-reader.yaml").read_text(encoding="utf-8")
    issued = _bash(_runbook_block("issue-reader"), stdin=template)
    print(f"[runbook] {issued.stderr.strip().splitlines()[-1]}")
    (credential,) = issued.stdout.splitlines()
    token = json.loads(credential)["token"]
    # The workstation's kubeconfig: the server's address is not the name the
    # client checks the certificate against, so `kubernetes` must be a SAN.
    admin_config = yaml.safe_load(k3s.kubeconfig.read_text(encoding="utf-8"))
    reader_kubeconfig.write_text(json.dumps({
        "apiVersion": "v1", "kind": "Config",
        "clusters": [{"name": "exomem", "cluster": {
            "server": k3s.host, "tls-server-name": "kubernetes",
            "certificate-authority-data": admin_config["clusters"][0]["cluster"]["certificate-authority-data"],
        }}],
        "users": [{"name": "reader", "user": {"token": token}}],
        "contexts": [{"name": "reader", "context": {"cluster": "exomem", "user": "reader"}}],
        "current-context": "reader",
    }), encoding="utf-8")
    reader_kubeconfig.chmod(0o600)
    print("[runbook] the reader reads status and logs, and no Secret, connect subresource or write")
    _bash(_runbook_block("check-reader"))
    # The block's checks are not vacuous: the admin identity passes the same one.
    admin_can = _as(k3s.kubeconfig, "auth", "can-i", "create", "pods", "--subresource=exec", "--all-namespaces")
    assert admin_can.stdout.strip() == "yes", admin_can
    assert _as(reader_kubeconfig, "get", "pods", "--namespace", cell).returncode == 0
    assert _as(reader_kubeconfig, "logs", "--namespace", cell, "runbook-probe").returncode == 0
    for denied in (
        ("get", "secrets", "--namespace", "exomem-cloud"),
        ("exec", "--namespace", cell, "runbook-probe", "--", "true"),
        ("delete", "pod", "--namespace", cell, "runbook-probe", "--dry-run=server"),
    ):
        result = _as(reader_kubeconfig, *denied)
        print(f"[runbook] reader {denied[0]}: exit={result.returncode} {result.stderr.strip()!r}")
        assert result.returncode != 0 and "forbidden" in result.stderr.lower(), (denied, result.stderr)
    # The next platform upgrade adopts what the issue applied.
    adopted = _as(k3s.kubeconfig, "get", "serviceaccount", "--namespace", "exomem-platform", "exomem-routine-reader", "-o", "json")
    metadata = json.loads(adopted.stdout)["metadata"]
    assert metadata["annotations"]["meta.helm.sh/release-name"] == "exomem-platform"
    assert metadata["labels"]["app.kubernetes.io/managed-by"] == "Helm"

    print("[runbook] revoke the reader; new requests fail once the token cache expires")
    _bash(_runbook_block("revoke-reader"))
    deadline = time.monotonic() + 15
    while (after := _as(reader_kubeconfig, "get", "pods", "--namespace", cell)).returncode == 0:
        assert time.monotonic() < deadline, "the revoked token still reads after 15 s"
        time.sleep(1)
    assert "unauthorized" in after.stderr.lower(), after.stderr

    # A deployment may set a shorter bound than the chart's default. The mint reads the deployed one from the
    # chart's ConfigMap, so it still mints, and each binding lapses within that bound.
    deployed_minutes = BREAK_GLASS_VALUES["maxTtlMinutes"] - 15
    print(f"[runbook] deploy a {deployed_minutes}-minute bound; mint a one-hour break-glass identity for the cell, "
          "bind a scratch namespace, use both, end it, then find it in the audit log")
    session = "\n".join((
        "set -e",
        _runbook_block("mint-break-glass"),
        'kubectl --kubeconfig "$BREAK_GLASS_KUBECONFIG" auth whoami',
        f'kubectl --kubeconfig "$BREAK_GLASS_KUBECONFIG" exec --namespace {cell} runbook-probe -- true',
        # The scratch namespace is not named by the mint, so the opening cannot exec there until the bind.
        f'if kubectl --kubeconfig "$BREAK_GLASS_KUBECONFIG" exec --namespace {scratch} scratch-probe -- true 2>/dev/null; '
        "then echo 'exec reached a namespace the mint did not name' >&2; exit 1; fi",
        _runbook_block("bind-break-glass"),
        f'kubectl --kubeconfig "$BREAK_GLASS_KUBECONFIG" exec --namespace {scratch} scratch-probe -- true',
        # An admin impersonating the group is break-glass use too. The request is refused (no binding names
        # that user) and is audited all the same.
        f'kubectl --kubeconfig "$ADMIN_KUBECONFIG" --as=impersonation-probe --as-group=exomem:break-glass '
        f'get pods --namespace {cell} >/dev/null 2>&1 || true',
        _runbook_block("end-break-glass-early"),
        _runbook_block("end-break-glass"),
        # No file for the identity outlives the task.
        'test -z "$(ls -A "$BREAK_GLASS_TMP")"',
        "sleep 2",
        f"docker cp {k3s.name}:{K3S_AUDIT_LOG} \"$AUDIT_LOG\"",
        _runbook_block("audit-break-glass"),
    ))
    _deploy_break_glass_bound(k3s.name, cell, deployed_minutes)
    try:
        started = datetime.now(UTC).replace(microsecond=0)
        result = _bash(session, cwd=REPO_ROOT)
    finally:
        _deploy_break_glass_bound(k3s.name, cell, BREAK_GLASS_VALUES["maxTtlMinutes"])
    lines = result.stdout.splitlines()
    # The mint's own progress, notAfter included, goes to stderr; the block prints the opening and the directory.
    progress = result.stderr.splitlines()
    print("[runbook] " + "\n[runbook] ".join([*progress, *(line for line in lines if not line.startswith("{"))]))
    enddate = next(line for line in progress if line.startswith("notAfter="))
    expires = datetime.strptime(enddate.removeprefix("notAfter="), "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
    assert (expires - datetime.now(UTC)).total_seconds() <= 3600 + 120, enddate
    # The mint asked for the deployed bound, not the chart's default: its bindings lapse that long after the mint.
    minted = next(line for line in progress if line.startswith("break-glass opening="))
    lapses = datetime.strptime(minted.rsplit(" lapses=", 1)[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert abs((lapses - started - timedelta(minutes=deployed_minutes)).total_seconds()) <= 120, (started, minted)
    opening_line = next(line for line in lines if line.startswith("opening="))
    user = opening_line.split()[0].removeprefix("opening=")
    assert re.fullmatch(rf"{BREAK_GLASS_VALUES['commonNamePrefix']}:{cell_id}:[0-9a-f]{{16}}", user), opening_line
    # The early end set the TTL label of each of the opening's bindings to the present, and admission accepted it.
    for namespace in (cell, scratch):
        labels = json.loads(_kubectl(k3s.name, ["get", "rolebinding", "--namespace", namespace,
                                                f"break-glass-{user.rsplit(':', 1)[1]}", "--output=json"]).stdout)["metadata"]["labels"]
        assert labels[BREAK_GLASS_VALUES["ttlLabel"]] == "0s", (namespace, labels)
    audit = [json.loads(line) for line in lines if line.startswith("{")]
    csr_events = [event for event in audit if event["objectRef"].get("resource") == "certificatesigningrequests"]
    assert {event["objectRef"].get("subresource") for event in csr_events} >= {None, "approval"}, csr_events
    exec_events = [
        event for event in audit
        if event["user"]["username"] == user and event["objectRef"].get("subresource") == "exec"
    ]
    assert {event["objectRef"]["namespace"] for event in exec_events} >= {cell, scratch}, exec_events
    assert {event["objectRef"]["name"] for event in exec_events} >= {"runbook-probe", "scratch-probe"}
    assert all("exomem:break-glass" in event["user"]["groups"] for event in exec_events)
    impersonated = [event for event in audit if "exomem:break-glass" in event.get("impersonatedUser", {}).get("groups", [])]
    assert impersonated and impersonated[0]["user"]["username"] != user, audit
    for event in audit:
        assert event["level"] == "Metadata", event
        assert "requestObject" not in event and "responseObject" not in event, event


# === move-cloud-cells-to-local-storage 3.2: local storage admission ===


def test_local_storage_admission_confines_backup_clones_and_retains_before_a_claim_delete(k3s: K3sCluster) -> None:
    from cellctl.manifests import (
        CORDON_TOLERATION,
        SNAPSHOT_NAME,
        CellManifestSpec,
        clone_claim_name,
        render_backup_job,
        render_clone_claim,
        render_namespace,
        render_network_policies,
        render_prepare_job,
        render_pvc,
        render_resource_quota,
        render_statefulset,
        render_volume_snapshot,
        snapshot_backup_name,
    )
    from cellctl.reconcile import RETAINED_DELETE_POLICY_NAME
    from cellctl.storage_config import LocalStorage

    local = LocalStorage()
    cellctl = "--as=system:serviceaccount:exomem-cloud:cellctl"
    documents = _render_platform("templates/cellctl.yaml", "templates/cell-local-storage.yaml", settings=(
        "--set-json", _cell_repositories(STANDIN_REPOSITORY),
    ))
    # Policies, RBAC and the snapshot CRDs; nothing here needs a workload.
    _apply_server_side(k3s.name, [doc for doc in documents if doc["kind"] != "Deployment"
                                  and doc["metadata"].get("namespace") != "exomem-platform"])
    spec = CellManifestSpec(cell_id=_cell_id(), image=STANDIN_REPOSITORY + "@sha256:" + "a" * 64, replicas=0,
                            read_only=False, storage_class=local.class_name, local_volume=True,
                            hold_started_at="2026-01-01T00:00:00+00:00")
    _apply_server_side(k3s.name, [render_namespace(spec), *render_network_policies(spec)])

    snapshot_name = snapshot_backup_name(SNAPSHOT_NAME, spec.cell_id, spec.hold_started_at)
    clone_name = clone_claim_name(snapshot_name)

    def as_cellctl(*args: str, document: dict | None = None) -> subprocess.CompletedProcess[str]:
        return _kubectl(k3s.name, [*args, "--dry-run=server", cellctl],
                        documents=None if document is None else [document], check=False)

    def create(document: dict) -> subprocess.CompletedProcess[str]:
        return as_cellctl("create", "--filename=-", document=document)

    def policies_ready() -> bool:
        for name in ("exomem-cellctl-scope", RETAINED_DELETE_POLICY_NAME):
            policy = json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy", name, "-o=json"]).stdout)
            status = policy.get("status", {})
            if status.get("observedGeneration") != policy["metadata"]["generation"]:
                return False
            assert not status.get("typeChecking", {}).get("expressionWarnings"), status
        # Type-check status can precede enforcement of this render's image repository, which an
        # earlier test on the shared cluster may have applied differently, so a Job must pass too.
        return (create(render_clone_claim(spec, snapshot_name=snapshot_name, clone_name=clone_name,
                                          clone_class=local.clone_class)).returncode == 0
                and create(prepare).returncode == 0)

    prepare = render_prepare_job(spec, node="selected-agent", image=spec.image)
    _wait_for(policies_ready, timeout=60, description="local storage admission")

    result = create(prepare)
    assert result.returncode == 0, result.stderr
    for secret_field in (
        {"containers": [{**prepare["spec"]["template"]["spec"]["containers"][0],
                         "env": [{"name": "FETCH_SECRET", "valueFrom": {
                             "secretKeyRef": {"name": "cell-object-store-key", "key": "key"}}}]}]},
        {"containers": [{**prepare["spec"]["template"]["spec"]["containers"][0],
                         "envFrom": [{"secretRef": {"name": "cell-object-store-key"}}]}]},
        {"imagePullSecrets": [{"name": "cell-object-store-key"}]},
    ):
        with_secret = copy.deepcopy(prepare)
        with_secret["spec"]["template"]["spec"].update(secret_field)
        result = create(with_secret)
        assert result.returncode != 0 and "cellctl may use only exact operator-selected" in result.stderr, result.stderr
    with_init = copy.deepcopy(prepare)
    init = copy.deepcopy(with_init["spec"]["template"]["spec"]["containers"][0])
    init.update(name="extra-init", command=["sh", "-c", "echo arbitrary-code"])
    with_init["spec"]["template"]["spec"]["initContainers"] = [init]
    result = create(with_init)
    assert result.returncode != 0 and "cellctl may use only exact operator-selected" in result.stderr, result.stderr
    # Kubernetes fixes these lifecycle fields; every hook can execute beyond the prepare no-op.
    for event in ("postStart", "preStop"):
        for handler in ({"exec": {"command": ["sh", "-c", "echo arbitrary-code"]}},
                        {"httpGet": {"host": "127.0.0.1", "path": "/", "port": 8080}}):
            with_hook = copy.deepcopy(prepare)
            with_hook["spec"]["template"]["spec"]["containers"][0]["lifecycle"] = {event: handler}
            result = create(with_hook)
            assert result.returncode != 0 and "cellctl may use only exact operator-selected" in result.stderr, result.stderr
    # An exec probe also runs its own command in the container.
    for probe in ("startupProbe", "livenessProbe", "readinessProbe"):
        with_probe = copy.deepcopy(prepare)
        with_probe["spec"]["template"]["spec"]["containers"][0][probe] = {
            "exec": {"command": ["sh", "-c", "echo arbitrary-code"]}}
        result = create(with_probe)
        assert result.returncode != 0 and "cellctl may use only exact operator-selected" in result.stderr, result.stderr

    for admitted in (render_pvc(spec), render_resource_quota(spec),
                     render_volume_snapshot(spec, snapshot_name=snapshot_name, snapshot_class=local.snapshot_class)):
        result = create(admitted)
        assert result.returncode == 0, result.stderr
    # Tasks 6.4 and 7.3: a local backup Job tolerates its node's cordon, so a
    # move's stopped backup runs on the cordoned agent the move leaves. No
    # wider toleration, and no cell pod, may.
    backup = render_backup_job(spec, bucket_name="b", endpoint="https://s3.example", retention="none")
    assert backup["spec"]["template"]["spec"]["tolerations"] == [CORDON_TOLERATION]
    result = create(backup)
    assert result.returncode == 0, result.stderr
    every_taint = copy.deepcopy(backup)
    every_taint["spec"]["template"]["spec"]["tolerations"][0].pop("key")
    serving = render_statefulset(spec)
    serving["spec"]["template"]["spec"]["tolerations"] = [dict(CORDON_TOLERATION)]
    foreign = render_clone_claim(spec, snapshot_name=snapshot_name, clone_name=clone_name, clone_class=local.clone_class)
    foreign["spec"]["dataSourceRef"]["name"] = "cell-snapshot-" + "0" * 10
    unconfigured = render_pvc(spec)
    unconfigured["spec"]["storageClassName"] = "local-path"
    for refused in (foreign, unconfigured, every_taint, serving):
        result = create(refused)
        assert result.returncode != 0 and "exomem-cellctl-scope" in result.stderr, result.stderr

    def volume(name: str, claim_namespace: str) -> dict:
        return {"apiVersion": "v1", "kind": "PersistentVolume", "metadata": {"name": name},
                "spec": {"capacity": {"storage": "10Gi"}, "accessModes": ["ReadWriteOnce"],
                         "persistentVolumeReclaimPolicy": "Delete", "storageClassName": local.class_name,
                         "claimRef": {"namespace": claim_namespace, "name": "cell-data"},
                         "csi": {"driver": local.driver, "volumeHandle": name}}}

    cell_volume, other_volume = "local-cell-volume", "local-other-volume"
    _apply_server_side(k3s.name, [volume(cell_volume, spec.namespace), volume(other_volume, "default"),
                                  render_pvc(spec)])

    def patch(name: str, body: dict) -> subprocess.CompletedProcess[str]:
        return as_cellctl("patch", "persistentvolume", name, "--type=merge", f"--patch={json.dumps(body)}")

    retain = {"spec": {"persistentVolumeReclaimPolicy": "Retain"}}
    assert patch(cell_volume, retain).returncode == 0
    for refused in (
        patch(other_volume, retain),
        patch(cell_volume, {"spec": {**retain["spec"], "capacity": {"storage": "20Gi"}}}),
        patch(cell_volume, {**retain, "metadata": {"labels": {"exomem.io/cell": "other"}}}),
        # Repointing the volume at another claim would hand a restore worker another cell's disk.
        patch(cell_volume, {"spec": {**retain["spec"], "claimRef": {"namespace": spec.namespace, "name": "other"}}}),
    ):
        assert refused.returncode != 0 and "exomem-cellctl-scope" in refused.stderr, refused.stderr

    def delete_claim() -> subprocess.CompletedProcess[str]:
        return as_cellctl("delete", "persistentvolumeclaim", "cell-data", f"--namespace={spec.namespace}")

    under_delete = delete_claim()
    assert under_delete.returncode != 0 and RETAINED_DELETE_POLICY_NAME in under_delete.stderr, under_delete.stderr
    _kubectl(k3s.name, ["patch", "persistentvolume", cell_volume, "--type=merge", f"--patch={json.dumps(retain)}"])
    _wait_for(lambda: delete_claim().returncode == 0, timeout=30, description="the claim delete once its volume is retained")


# === automate-cloud-releases 3.1: the clone restore Job on real K3s ===


def _restore_job_fixture(k3s: K3sCluster, image: str):
    from cellctl.manifests import CellManifestSpec, render_namespace, render_network_policies

    spec = CellManifestSpec(
        cell_id=_cell_id(),
        image=image,
        replicas=0,
        read_only=False,
        storage_class="local-path",
        local_volume=True,
        hold_started_at="2026-01-01T00:00:00+00:00",
    )
    namespace = spec.namespace
    # A pod in a labelled cell namespace is admitted only once the
    # default-deny NetworkPolicy exists, so the seed lands the policies the
    # same way reconcile renders them before any Job.
    _apply_server_side(k3s.name, [render_namespace(spec), *render_network_policies(spec)])

    # The restore Job's env resolves the two Secrets a live cell namespace
    # holds -- cell-credentials' backup-password and the custodian's
    # cell-object-store-key -- even though the clone command never calls
    # restic. Without them the pod waits in CreateContainerConfigError.
    def secret(name: str, data: dict[str, str]) -> dict:
        return {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": name, "namespace": namespace},
            "type": "Opaque",
            "stringData": data,
        }

    _apply_server_side(
        k3s.name,
        [
            secret("cell-credentials", {"backup-password": "k3s-test-password"}),
            secret(OBJECT_STORE_KEY_SECRET, {OBJECT_STORE_KEY_ID_FIELD: MINIO_ACCESS_KEY,
                                             OBJECT_STORE_KEY_SECRET_FIELD: MINIO_SECRET_KEY}),
        ],
    )

    def claim(name: str) -> dict:
        return {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": {"name": name, "namespace": namespace},
            "spec": {
                "accessModes": ["ReadWriteOnce"],
                "storageClassName": "local-path",
                "resources": {"requests": {"storage": "64Mi"}},
            },
        }

    clone_claim = "cell-clone-acknowledged"
    _apply_server_side(k3s.name, [claim(spec.pvc_name), claim(clone_claim)])

    def helper_job(name: str, command: str) -> dict:
        # The namespace enforces the restricted Pod Security the chart sets,
        # so the helper runs as the runtime identity the real Jobs do, and
        # the files it seeds are already owned the way a target's are.
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": name, "namespace": namespace},
            "spec": {
                "backoffLimit": 0,
                "template": {
                    "spec": {
                        "restartPolicy": "Never",
                        "securityContext": {
                            "runAsNonRoot": True,
                            "runAsUser": 10001,
                            "runAsGroup": 10001,
                            "fsGroup": 10001,
                            "fsGroupChangePolicy": "OnRootMismatch",
                            "seccompProfile": {"type": "RuntimeDefault"},
                        },
                        "containers": [
                            {
                                "name": "helper",
                                "image": image,
                                "command": ["sh", "-c", command],
                                "securityContext": {
                                    "allowPrivilegeEscalation": False,
                                    "readOnlyRootFilesystem": True,
                                    "capabilities": {"drop": ["ALL"]},
                                },
                                "volumeMounts": [
                                    {"name": "data", "mountPath": "/data"},
                                    {"name": "clone", "mountPath": "/clone"},
                                ],
                            }
                        ],
                        "volumes": [
                            {"name": "data", "persistentVolumeClaim": {"claimName": spec.pvc_name}},
                            {"name": "clone", "persistentVolumeClaim": {"claimName": clone_claim}},
                        ],
                    }
                },
            },
        }

    def run_job(document: dict) -> str:
        name = document["metadata"]["name"]
        _kubectl(k3s.name, ["create", "--filename=-"], documents=[document])
        wait = _kubectl(k3s.name, ["wait", "--for=condition=complete", f"job/{name}",
                                  f"--namespace={namespace}", "--timeout=120s"], check=False)
        logs = _kubectl(k3s.name, ["logs", f"job/{name}", f"--namespace={namespace}"], check=False)
        assert wait.returncode == 0, f"{wait.stderr}\n{logs.stdout}{logs.stderr}"
        assert logs.returncode == 0, logs.stderr
        return logs.stdout

    return spec, clone_claim, helper_job, run_job


def test_clone_restore_copy_command_on_real_k3s(k3s: K3sCluster) -> None:
    """An old image restores its clone and leaves the volume root intact."""
    from cellctl.manifests import render_clone_restore_job

    image = _import_image(k3s.name, _build_standin_image(IMAGE_DIR), repository=STANDIN_REPOSITORY)
    spec, clone_claim, helper_job, run_job = _restore_job_fixture(k3s, image)
    acknowledged = "k3s-acknowledged-write"
    run_job(
        helper_job(
            "clone-restore-seed",
            "mkdir -p /clone/vault /clone/host /data/vault /data/host && "
            f"printf %s {acknowledged} > /clone/vault/ack && "
            "printf %s keeper > /data/keeper && "
            "printf %s target > /data/vault/created-by-target",
        ),
    )

    # The manifest reconcile renders for the attempt's clone restore; the
    # forced failure that would have run it lives at the decision level, in
    # test_upgrade_snapshot_restore.py.
    logs = run_job(render_clone_restore_job(spec, snapshot_claim=clone_claim))
    # The source command always logs completion, so a successful copy without it used the legacy script.
    assert "cell-restore: clone restore complete" not in logs

    run_job(
        helper_job(
            "clone-restore-verify",
            f'test "$(cat /data/vault/ack)" = {acknowledged} && '
            "test ! -e /data/vault/created-by-target && "
            'test "$(cat /data/keeper)" = keeper',
        ),
    )



def test_source_cell_subcommands_back_up_prune_and_restore(k3s: K3sCluster) -> None:
    """The rendered Jobs run the source-built cell commands and real restic against MinIO."""
    from cellctl.k8s_client import _backup_report
    from cellctl.manifests import render_backup_job, render_clone_restore_job, render_restore_job

    source_image = os.environ.get("CELLCTL_K3S_IMPORT_IMAGE")
    assert source_image, "the protected-import group must provide the source-built Cloud image"
    image = _import_image(k3s.name, source_image, repository="cellctl-import.test/exomem-cell")
    spec, clone_claim, helper_job, run_job = _restore_job_fixture(k3s, image)
    endpoint = f"http://{k3s.minio_ip}:443"
    anchors = {"backup_endpoint": endpoint, "backup_bucket": BUCKET_NAME}
    repository = {"endpoint": endpoint, "bucket_name": BUCKET_NAME, **anchors}
    run_job(helper_job(
        "seed-backup",
        "mkdir -p /data/vault/.exomem/schema /data/host /clone/vault /clone/host && "
        "touch /data/vault/.exomem/schema/SKILL.md && "
        "printf restic > /data/vault/marker && printf backed-up-host > /data/host/marker && "
        "printf untouched > /data/keeper && printf clone > /clone/vault/marker && "
        "printf cloned-host > /clone/host/marker",
    ))

    started = datetime.now(UTC)
    created = []
    with _admin_api_client(k3s) as api:
        cluster = ClusterClient(api)
        for offset, retention in enumerate(("daily", "none", "none", "daily")):
            hold = replace(spec, hold_started_at=(started + timedelta(seconds=offset)).isoformat())
            backup = render_backup_job(hold, retention=retention, **repository)
            logs = run_job(backup)
            assert any("cloud_operation_check" in line and "operation=backup" in line and "verdict=pass" in line
                       for line in logs.splitlines()), logs
            report = cluster._job_pod_termination_message(spec.namespace, backup["metadata"]["name"])
            snapshot, used, total = _backup_report(report)
            assert snapshot is not None and re.fullmatch(r"[a-f0-9]{64}", snapshot)
            assert used is not None and total is not None
            created.append(snapshot)

    # Across midnight restic can keep two daily points and the oldest. Four distinct backups
    # still leave at least one obsolete point for the final prune to remove.
    listing = render_backup_job(spec, retention="none", **repository)
    listing["metadata"]["name"] = "list-backup-snapshots"
    listing["spec"]["template"]["spec"]["containers"][0]["command"] = ["restic", "snapshots", "--json"]
    kept = {snapshot["id"] for snapshot in json.loads(run_job(listing))}
    latest = created[-1]
    assert len(set(created)) == len(created)
    assert {created[0], latest} <= kept < set(created)

    run_job(helper_job(
        "change-backed-up-paths",
        "printf changed > /data/vault/marker && printf extra > /data/host/extra",
    ))
    restore = render_restore_job(spec, snapshot_id=latest, **repository)
    logs = run_job(restore)
    assert any("cloud_operation_check" in line and "operation=restore" in line and "verdict=pass" in line
               for line in logs.splitlines()), logs
    run_job(helper_job(
        "verify-restic-restore",
        'test "$(cat /data/vault/marker)" = restic && test "$(cat /data/host/marker)" = backed-up-host && '
        'test ! -e /data/host/extra && test "$(cat /data/keeper)" = untouched',
    ))

    clone_hold = replace(spec, hold_started_at=(started + timedelta(seconds=len(created))).isoformat())
    logs = run_job(render_clone_restore_job(clone_hold, snapshot_claim=clone_claim, **anchors))
    assert "cell-restore: clone restore complete" in logs
    run_job(helper_job(
        "verify-clone-restore",
        'test "$(cat /data/vault/marker)" = clone && test "$(cat /data/host/marker)" = cloned-host && '
        'test ! -e /data/vault/.exomem && test "$(cat /data/keeper)" = untouched',
    ))

def test_topolvm_node_agent_writes_only_its_own_node_and_volumes(k3s: K3sCluster) -> None:
    # TopoLVM's chart lets its node agent write every Node and LogicalVolume;
    # the platform's admission confines each agent's token to its own node.
    documents = _render_platform(
        "charts/topolvm/templates/crds/topolvm.io_logicalvolumes.yaml",
        "charts/topolvm/templates/node/clusterrole.yaml",
        "charts/topolvm/templates/node/clusterrolebinding.yaml",
        "templates/cell-local-storage.yaml",
    )
    _apply_server_side(k3s.name, [doc for doc in documents if doc["kind"] in {
        "CustomResourceDefinition", "ClusterRole", "ClusterRoleBinding",
        "ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"}])
    (agent,) = [subject for doc in documents if doc["kind"] == "ClusterRoleBinding"
                for subject in doc["subjects"] if subject["name"].endswith("-topolvm-node")]
    node = _kubectl(k3s.name, ["get", "nodes", "-o=jsonpath={.items[0].metadata.name}"]).stdout.strip()

    def as_agent_on(token_node: str, *args: str, document: dict | None = None) -> subprocess.CompletedProcess[str]:
        return _kubectl(k3s.name, [
            *args, "--dry-run=server", f"--as=system:serviceaccount:{agent['namespace']}:{agent['name']}",
            f"--as-user-extra=authentication.kubernetes.io/node-name={token_node}",
        ], documents=None if document is None else [document], check=False)

    def volume(node_name: str) -> dict:
        return {"apiVersion": "topolvm.io/v1", "kind": "LogicalVolume", "metadata": {"name": "cell-volume"},
                "spec": {"name": "cell-volume", "nodeName": node_name, "size": "1Gi", "deviceClass": "thin"}}

    def annotate_capacity(token_node: str) -> subprocess.CompletedProcess[str]:
        return as_agent_on(token_node, "patch", "node", node, "--type=merge",
                           '--patch={"metadata":{"annotations":{"capacity.topolvm.io/thin":"1073741824"}}}')

    def policies_ready() -> bool:
        for name in ("exomem-topolvm-node-volumes", "exomem-topolvm-node-self"):
            policy = json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy", name, "-o=json"]).stdout)
            status = policy.get("status", {})
            if status.get("observedGeneration") != policy["metadata"]["generation"]:
                return False
            assert not status.get("typeChecking", {}).get("expressionWarnings"), status
        refused = as_agent_on("another-node", "create", "--filename=-", document=volume(node))
        return refused.returncode != 0 and "exomem-topolvm-node-volumes" in refused.stderr

    _wait_for(policies_ready, timeout=60, description="the TopoLVM node agent policies")

    own_volume = as_agent_on(node, "create", "--filename=-", document=volume(node))
    assert own_volume.returncode == 0, own_volume.stderr
    other_volume = as_agent_on(node, "create", "--filename=-", document=volume("another-node"))
    assert other_volume.returncode != 0 and "exomem-topolvm-node-volumes" in other_volume.stderr, other_volume.stderr

    own_node = annotate_capacity(node)
    assert own_node.returncode == 0, own_node.stderr
    other_node = annotate_capacity("another-node")
    assert other_node.returncode != 0 and "exomem-topolvm-node-self" in other_node.stderr, other_node.stderr
    relabel = as_agent_on(node, "label", "node", node, "node-restriction.kubernetes.io/exomem-local-storage=true")
    assert relabel.returncode != 0 and "exomem-topolvm-node-self" in relabel.stderr, relabel.stderr


def test_catalogue_build_admission_denies_placement_and_volume_forgery(k3s: K3sCluster) -> None:
    """A genuine build is admitted; a stolen controller token cannot widen its placement or mounts."""
    from cellctl.manifests import (
        CellManifestSpec,
        ResourceSettings,
        render_catalogue_build_job,
        render_namespace,
        render_network_policies,
        render_resource_quota,
    )

    image = STANDIN_REPOSITORY + "@sha256:" + "a" * 64
    documents = _render_platform("templates/cellctl.yaml", settings=(
        "--set", "cellctl.cataloguePrewarm=true",
        "--set-json", _cell_repositories(STANDIN_REPOSITORY),
    ))
    _apply_server_side(k3s.name, [doc for doc in documents if doc["kind"] != "Deployment"])
    deployment = next(doc for doc in documents
                      if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "cellctl")
    env = {entry["name"]: entry.get("value") for entry in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
    profile = json.loads(env["CELLCTL_CATALOGUE_BUILD_RESOURCES"])
    spec = CellManifestSpec(_cell_id(), image, 1, False, catalogue_build_resources=ResourceSettings(
        profile["requests"]["cpu"], profile["limits"]["cpu"], profile["requests"]["memory"], profile["limits"]["memory"]))
    _apply_server_side(k3s.name, [render_namespace(spec), *render_network_policies(spec)])
    build = render_catalogue_build_job(spec, deadline_seconds=1800, node=k3s.name)
    controller = "--as=system:serviceaccount:exomem-cloud:cellctl"

    def dry_run(document):
        return _kubectl(k3s.name, ["create", "--dry-run=server", "--filename=-", controller],
                        documents=[document], check=False)

    def policy_settled():
        policy = json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy",
                                              "exomem-cellctl-scope", "-o=json"]).stdout)
        status = policy.get("status", {})
        if status.get("observedGeneration") != policy["metadata"]["generation"]:
            return False
        assert not status.get("typeChecking", {}).get("expressionWarnings"), status
        # Type-check status can precede enforcement of the updated placement rule.
        return dry_run(build).returncode == 0

    _wait_for(policy_settled, timeout=60, description="admission to admit the catalogue build")
    for document in (build, render_resource_quota(spec)):
        admitted = dry_run(document)
        assert admitted.returncode == 0, admitted.stderr
    for described, mutate in (
        ("nodeName", lambda pod: pod.update(nodeName=k3s.name)),
        ("priorityClassName", lambda pod: pod.update(priorityClassName="system-cluster-critical")),
        ("extra volume", lambda pod: pod["volumes"].append({"name": "extra", "emptyDir": {}})),
        ("arbitrary affinity", lambda pod: pod.update(affinity={"podAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": [{"topologyKey": "kubernetes.io/hostname",
                                                                  "labelSelector": {"matchLabels": {"app": "other"}}}]}})),
        ("missing affinity", lambda pod: pod.pop("affinity")),
        ("arbitrary entrypoint", lambda pod: pod["containers"][0].update(command=["sleep", "600"])),
    ):
        attack = copy.deepcopy(build)
        mutate(attack["spec"]["template"]["spec"])
        denied = dry_run(attack)
        assert denied.returncode != 0 and "exomem-cellctl-scope" in denied.stderr, (described, denied.stderr)


# A cell on an unmapped image gets EXOMEM_ names; one on settings release S1 or later gets EVERMATTER_ names.
@pytest.mark.parametrize("release", [None, "v0.206.0"])
def test_closed_cell_workload_admission_accepts_rendered_operations(k3s: K3sCluster, release: str | None) -> None:
    """The native policy must admit each operation while refusing a changed pod shape, under either prefix."""
    from cellctl.export_layout import MAX_PARTS
    from cellctl.imports import ImportRow
    from cellctl.manifests import (
        STORE_MIGRATION_ENV,
        ResourceSettings,
        render_backup_job,
        render_catalogue_build_job,
        render_clone_restore_job,
        render_import_job,
        render_namespace,
        render_network_policies,
        render_restic_verify_job,
        render_restore_job,
        render_secret,
        render_statefulset,
    )

    from .test_platform_chart_headers import ARTIFACT_BROKER_ARGS, _public_key_pem

    proof_key, grant_key = (_public_key_pem() for _ in range(2))
    endpoint = "https://backup.example"
    bucket = "cell-backups"
    staging_bucket = "cell-staging"
    cell_id, ordinary_cell_id, registration_cell_id = _cell_id(), _cell_id(), _cell_id()
    session_cell_id = _cell_id()
    registration_url = (
        "https://exomem-protected-executor.exomem-protected-executor.svc:8770/internal/v1/import-recipient/register"
    )
    model_env = {"EXOMEM_DISABLE_CLIP": "1"}
    settings = (
        *ARTIFACT_BROKER_ARGS,
        "--set", "cloudGateway.artifactTransportEnabled=true",
        "--set", "operatorDeploy.enabled=true",
        "--set-string", "operatorDeploy.sourceRepository=example/standin",
        "--set-string", "operatorDeploy.registryReadSecretName=registry-read",
        "--set-string", "operatorDeploy.minimumRelease=1.2.3",
        "--set", "cellOperations.enforcePodTemplates=true",
        "--set", "cellOperations.allowProtectedImportRegistration=true",
        # Registration requires the executor's chart; only the namespace and the address are read from it here.
        "--set", "protectedExecutor.enabled=true",
        "--set-string", "protectedExecutor.image=" + STANDIN_REPOSITORY + "@sha256:" + "b" * 64,
        "--set-string", "protectedExecutor.substrateOrigin=https://substrate.example",
        "--set", "cellStorage.local.enabled=true",
        "--set", "cellStorage.local.reservations=false",
        "--set-json", f"cellOperations.proofPublicKeys={json.dumps([proof_key])}",
        "--set-json", f"cellOperations.grantPublicKeys={json.dumps([grant_key])}",
        "--set-json", f"cellctl.facesHostedCellIds={json.dumps([cell_id])}",
        "--set-json", "cellctl.readEngineCells=" + json.dumps({cell_id: {"read_memory": "shadow"}}),
        "--set-json", f"cellctl.modelEnvironment={json.dumps(model_env)}",
        "--set", "cellctl.cataloguePrewarm=true",
        "--set-string", f"cellData.endpoint={endpoint}",
        "--set-string", f"cellData.backupBucketName={bucket}",
        "--set-string", f"cellData.stagingBucketName={staging_bucket}",
        "--set-string", "cellctl.b2Endpoint=https://older-backup.example",
        "--set-string", "cellctl.b2BucketName=older-backups",
        "--set-json", _cell_repositories(STANDIN_REPOSITORY),
        "--set-json", f"cloudGateway.uploadCellIds={json.dumps([session_cell_id])}",
        "--set-json", f'cloudGateway.uploadSessions={{"cellIds":["{session_cell_id}"],"maxGiB":4}}',
        "--set", "traefik.ports.websecure.transport.respondingTimeouts.readTimeout=900s",
    )
    documents = _render_platform("templates/cellctl.yaml", settings=settings)
    _apply_server_side(k3s.name, [doc for doc in documents if doc["kind"] != "Deployment"])
    deployment = next(doc for doc in documents if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "cellctl")
    env = {entry["name"]: entry.get("value") for entry in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["CELLCTL_IMPORT_REGISTRATION_URL"] == registration_url
    profile = json.loads(env["CELLCTL_CATALOGUE_BUILD_RESOURCES"])
    now = datetime.now(UTC)
    image = STANDIN_REPOSITORY + "@sha256:" + "a" * 64
    spec = CellManifestSpec(
        cell_id, image, 0, False, hold_kind="backup", hold_started_at=now.isoformat(),
        image_releases={image.rsplit("@", 1)[1]: release} if release else {},
        enforce_pod_templates=True, proof_public_key=proof_key, grant_public_key=grant_key,
        object_store_endpoint=endpoint, object_store_bucket=staging_bucket,
        faces_hosted=True, model_env=model_env, read_engine_modes={"read_memory": "shadow", "record_memory": "off"},
        job_egress_except=tuple(env["CELLCTL_JOB_EGRESS_EXCEPT"].split(",")),
        catalogue_build_resources=ResourceSettings(profile["requests"]["cpu"], profile["limits"]["cpu"],
                                                  profile["requests"]["memory"], profile["limits"]["memory"]),
    )
    ordinary_spec = replace(spec, cell_id=ordinary_cell_id, faces_hosted=False, read_engine_modes=None)
    registration_spec = replace(ordinary_spec, cell_id=registration_cell_id,
                                import_registration_url=registration_url,
                                protected_executor_namespace=env["CELLCTL_PROTECTED_EXECUTOR_NAMESPACE"])
    # The chart pins an upload cell's upload key to the proof key; the cap is maxGiB in bytes.
    session_spec = replace(ordinary_spec, cell_id=session_cell_id, upload_public_key=proof_key,
                           upload_session_max_bytes=4 * 2**30)
    registration_namespace = render_namespace(registration_spec)
    registration_namespace["metadata"]["labels"]["exomem.io/import-registration"] = "true"
    *registration_baseline, registration_egress = render_network_policies(registration_spec)
    _apply_server_side(k3s.name, [
        render_namespace(spec), render_namespace(ordinary_spec), registration_namespace, render_namespace(session_spec),
        {"apiVersion": "v1", "kind": "ServiceAccount",
         "metadata": {"name": "exomem-import-serving", "namespace": registration_spec.namespace},
         "automountServiceAccountToken": False},
        *render_network_policies(spec), *render_network_policies(ordinary_spec), *render_network_policies(session_spec),
        *registration_baseline,
    ])
    controller = "--as=system:serviceaccount:exomem-cloud:cellctl"

    def dry_run(document):
        return _kubectl(k3s.name, ["create", "--dry-run=server", "--filename=-", controller],
                        documents=[document], check=False)

    backup = render_backup_job(spec, bucket_name=bucket, endpoint=endpoint, retention="none",
                               backup_endpoint=endpoint, backup_bucket=bucket)
    # hosted-tenant-cell: a store migration's tagged pre-upgrade backup.
    restore_point = render_backup_job(spec, bucket_name=bucket, endpoint=endpoint, retention="restore-point",
                                      backup_endpoint=endpoint, backup_bucket=bucket)
    restore = render_restore_job(spec, bucket_name=bucket, endpoint=endpoint, snapshot_id="a" * 64,
                                 backup_endpoint=endpoint, backup_bucket=bucket)
    clone = hold_job_name("cell-clone", now.isoformat())
    clone_restore = render_clone_restore_job(spec, snapshot_claim=clone, backup_endpoint=endpoint, backup_bucket=bucket)
    verification = dict(attempt_id="example", part=1, total=4, download_kib_per_second=100,
                        deadline_seconds=60, start_before=int(now.timestamp()) + 600, statefulset_uid="test-statefulset")
    import_item = ImportRow(str(uuid.uuid4()), cell_id, "adopt", 23, 1, "uploaded", now,
                            ciphertext_sha256="a" * 64, ciphertext_bytes=256)
    export_item = ExportRow(str(uuid.uuid4()), cell_id, "requested", now,
                            archive_bytes=64, archive_sha256="a" * 64, archive_version_id="example-version")
    registration_workload = render_statefulset(registration_spec)
    session_workload = render_statefulset(session_spec)
    # name-the-serving-vault D4: a cell's label, primary vault and read-only switch, all four names at once.
    serving_vault_workload = render_statefulset(replace(
        ordinary_spec, operator_read_only=True,
        serving_vault=(("EXOMEM_VAULT_LABEL", "Old memory"), ("EXOMEM_PRIMARY_VAULT_LABEL", "Home"),
                       ("EXOMEM_PRIMARY_VAULT_ADDRESS", "https://memory.example/mcp"),
                       ("EXOMEM_PRIMARY_VAULT_ID", "cccccccccccccccc"))))
    selected = render_statefulset(spec)
    operations = [selected, render_statefulset(ordinary_spec), registration_workload, registration_egress,
                  session_workload, serving_vault_workload,
                  render_prepare_job(spec, node=k3s.name, image=image),
                  render_catalogue_build_job(spec, deadline_seconds=60, node=k3s.name), backup, restore_point, restore,
                  clone_restore,
                  render_restic_verify_job(spec, bucket_name=bucket, endpoint=endpoint, **verification),
                  render_restic_verify_job(replace(spec, b2_key_id="older-key"), bucket_name="older-backups",
                                           endpoint="https://older-backup.example", **verification)]
    operations.extend(render_import_job(spec, import_item, phase, deadline_seconds=60,
                                        url="https://backup.example/import") for phase in PHASES)
    # A full multipart manifest exercises the native admission cost bound for the variable argument tail.
    urls = [f"https://backup.example/export?partNumber={part}" for part in range(1, MAX_PARTS + 1)]
    operations.extend(render_export_job(spec, export_item, phase, deadline_seconds=60, size=export_size(ARCHIVE_BOUND),
                                        part_urls=urls)
                      for phase in (PAUSE, PACK, UPLOAD, VERIFY))

    def policy_settled():
        policy = json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy",
                                              "exomem-cellctl-scope", "-o=json"]).stdout)
        status = policy.get("status", {})
        if status.get("observedGeneration") != policy["metadata"]["generation"] or "typeChecking" not in status:
            return False
        assert not status.get("typeChecking", {}).get("expressionWarnings"), status
        return all(dry_run(workload).returncode == 0 for workload in (backup, operations[1], registration_workload))

    _wait_for(policy_settled, timeout=60, description="admission to accept the current closed backup template")
    clone_result = dry_run(clone_restore)
    assert clone_result.returncode == 0, ("the rendered clone restore is refused as cellctl", clone_result.stderr)
    for operation in operations:
        result = dry_run(operation)
        assert result.returncode == 0, (operation["metadata"]["name"], result.stderr)

    # Only a listed session cell may carry the session settings, only at the chart's cap, and never the switch alone:
    # without the cap the cell serves its built-in default, which can exceed the chart's.
    switch_only = copy.deepcopy(session_workload)
    serving_env = switch_only["spec"]["template"]["spec"]["containers"][0]["env"]
    serving_env[:] = [entry for entry in serving_env if not entry["name"].endswith("UPLOAD_SESSION_MAX_BYTES")]
    for described, workload in (
        ("a raised cap", render_statefulset(replace(session_spec, upload_session_max_bytes=8 * 2**30))),
        ("sessions on an unlisted cell", render_statefulset(replace(ordinary_spec, upload_session_max_bytes=4 * 2**30))),
        ("the switch without the cap", switch_only),
    ):
        denied = dry_run(workload)
        assert denied.returncode != 0 and "only the serving and init environment" in denied.stderr, (described, denied.stderr)

    serving_manifest = copy.deepcopy(registration_workload)
    serving_manifest["spec"]["replicas"] = 1
    result = dry_run(serving_manifest)
    assert result.returncode == 0, result.stderr
    for edit in (
        lambda workload: workload["metadata"].update(name="other"),
        lambda workload: workload["spec"].update(replicas=2),
        lambda workload: workload["spec"].update(ordinals={"start": 1}),
    ):
        changed = copy.deepcopy(serving_manifest)
        edit(changed)
        result = dry_run(changed)
        assert result.returncode != 0 and "canonical protected serving Pod" in result.stderr, result.stderr

    def registration_sources(pod):
        return next(volume for volume in pod["volumes"] if volume["name"] == "import-recipient")["projected"]["sources"]

    for edit, message in (
        (lambda pod: pod.update(serviceAccountName="default"), "dedicated account"),
        (lambda pod: registration_sources(pod)[0]["serviceAccountToken"].update(audience="another-audience"),
         "mount only its own data"),
        (lambda pod: registration_sources(pod)[0]["serviceAccountToken"].update(expirationSeconds=601),
         "mount only its own data"),
        (lambda pod: registration_sources(pod)[1]["configMap"].update(name="another-ca"),
         "mount only its own data"),
        (lambda pod: next(volume for volume in pod["volumes"] if volume["name"] == "import-reply")["emptyDir"].pop("medium"),
         "mount only its own data"),
        (lambda pod: pod["initContainers"][0]["volumeMounts"].append(
            {"name": "import-recipient", "mountPath": "/run/exomem/import-recipient", "readOnly": True}),
         "mount only its own data"),
        (lambda pod: next(mount for mount in pod["containers"][0]["volumeMounts"]
                          if mount["name"] == "import-recipient").update(subPath="token"),
         "mount overrides"),
        (lambda pod: next(entry for entry in pod["containers"][0]["env"]
                          if entry["name"] == spec.env_name("EXOMEM_CLOUD_IMPORT_REGISTRATION_URL")).update(
             value="https://elsewhere.invalid/internal/v1/import-recipient/register"),
         "model settings supplied by the platform"),
    ):
        changed = copy.deepcopy(registration_workload)
        edit(changed["spec"]["template"]["spec"])
        result = dry_run(changed)
        assert result.returncode != 0 and message in result.stderr, (message, result.stderr)

    # hosted-tenant-cell: every rendered StatefulSet above gives cell-init the store migration key. No other
    # container may hold it, and cell-init may take it only from its own Secret field, never as a literal.
    key_name = spec.env_name(STORE_MIGRATION_ENV)
    key_reference = {"name": key_name, "valueFrom": {
        "secretKeyRef": {"name": "cell-credentials", "key": "store-migration", "optional": True}}}
    literal_key = {"name": key_name, "value": "migrate:" + "a" * 64}
    borrowed_key = {"name": key_name, "valueFrom": {
        "secretKeyRef": {"name": "cell-credentials", "key": "cell-token"}}}
    # The image reads the key under either prefix, so the prefix the pod does not use gets no Secret field either.
    other_prefix_key = {**key_reference, "name": ("EXOMEM_" if key_name.startswith("EVERMATTER_")
                                                  else "EVERMATTER_") + "CLOUD_STORE_MIGRATION"}
    for containers, entry in (("containers", key_reference), ("initContainers", literal_key),
                              ("initContainers", borrowed_key), ("initContainers", other_prefix_key)):
        changed = copy.deepcopy(operations[1])
        env = changed["spec"]["template"]["spec"][containers][0]["env"]
        env[:] = [item for item in env if item["name"] != key_name] + [entry]
        result = dry_run(changed)
        assert result.returncode != 0 and "named Secret fields" in result.stderr, (containers, entry, result.stderr)
    for job in (operations[-1], render_import_job(spec, import_item, PHASES[0], deadline_seconds=60,
                                                  url="https://backup.example/import")):
        changed = copy.deepcopy(job)
        changed["spec"]["template"]["spec"]["containers"][0]["env"].append(key_reference)
        result = dry_run(changed)
        assert result.returncode != 0 and ("named Secret fields" in result.stderr
                                           or "declared environment" in result.stderr), result.stderr

    premature = render_statefulset(replace(ordinary_spec, import_registration_url=registration_url))
    result = dry_run(premature)
    assert result.returncode != 0 and "registration egress label" in result.stderr, result.stderr
    requested_namespace = render_namespace(replace(ordinary_spec, cell_id=_cell_id()))
    requested_namespace["metadata"]["labels"]["exomem.io/import-registration"] = "true"
    result = dry_run(requested_namespace)
    assert result.returncode != 0 and "Only the platform" in result.stderr, result.stderr
    result = _kubectl(k3s.name, ["label", "--dry-run=server", "namespace", registration_spec.namespace,
                                "exomem.io/import-registration-", controller], check=False)
    assert result.returncode != 0 and "Only the platform" in result.stderr, result.stderr
    result = _kubectl(k3s.name, ["delete", "--dry-run=server", "namespace", registration_spec.namespace, controller],
                      check=False)
    assert result.returncode == 0, result.stderr
    serving = f"--as=system:serviceaccount:{registration_spec.namespace}:exomem-import-serving"
    for identity in (controller, serving):
        result = _kubectl(k3s.name, ["auth", "can-i", "create", "serviceaccounts", "--subresource=token",
                                    "--namespace", registration_spec.namespace, identity], check=False)
        assert result.stdout.strip() == "no", (result.stdout, result.stderr)

    for edit in (
        lambda policy: policy["podSelector"].pop("matchExpressions"),
        lambda policy: policy["podSelector"]["matchLabels"].pop("exomem.io/import-registration"),
        lambda policy: policy["egress"][0]["to"][0]["podSelector"]["matchLabels"].update(
            {"app.kubernetes.io/name": "another-service"}),
    ):
        changed_egress = copy.deepcopy(registration_egress)
        edit(changed_egress["spec"])
        result = dry_run(changed_egress)
        assert result.returncode != 0 and "only its own serving Pod" in result.stderr, result.stderr
    unrelated = copy.deepcopy(backup)
    unrelated["spec"]["template"]["metadata"]["labels"]["exomem.io/import-registration"] = "true"
    result = dry_run(unrelated)
    assert result.returncode != 0 and "registration egress label" in result.stderr, result.stderr

    protected = render_import_job(
        spec, replace(import_item, operation_grant="fixture-grant"), "import",
        deadline_seconds=60, url="https://backup.example/import",
    )
    command = protected["spec"]["template"]["spec"]["containers"][0]["command"]
    command.insert(-1, "--require-recipient-grant")
    result = dry_run(protected)
    assert result.returncode == 0, result.stderr
    command.pop()
    result = dry_run(protected)
    assert result.returncode != 0 and "fixed command for its named phase" in result.stderr, result.stderr

    statefulset = render_statefulset(spec)
    environment = statefulset["spec"]["template"]["spec"]["containers"][0]["env"]
    uid = {
        "name": spec.env_name("EXOMEM_CLOUD_SERVING_POD_UID"),
        "valueFrom": {"fieldRef": {"apiVersion": "v1", "fieldPath": "metadata.uid"}},
    }
    environment.append(uid)
    result = dry_run(statefulset)
    assert result.returncode == 0, result.stderr
    uid["valueFrom"]["fieldRef"]["fieldPath"] = "metadata.name"
    result = dry_run(statefulset)
    assert result.returncode != 0 and "named Secret fields" in result.stderr, result.stderr
    uid.pop("valueFrom")
    uid["value"] = str(uuid.uuid4())
    result = dry_run(statefulset)
    assert result.returncode != 0 and "named Secret fields" in result.stderr, result.stderr

    statefulset = render_statefulset(spec)
    environment = statefulset["spec"]["template"]["spec"]["containers"][0]["env"]
    next(entry for entry in environment if entry["name"] == spec.env_name("EXOMEM_CLOUD_CELL"))["value"] = "0"
    result = dry_run(statefulset)
    assert result.returncode != 0 and "must keep Cloud mode" in result.stderr, result.stderr

    statefulset = render_statefulset(ordinary_spec)
    environment = statefulset["spec"]["template"]["spec"]["containers"][0]["env"]
    environment.append({"name": spec.env_name("EXOMEM_FACES_HOSTED"), "value": "1"})
    result = dry_run(statefulset)
    assert result.returncode != 0 and "model settings supplied by the platform" in result.stderr, result.stderr

    serving_env = selected["spec"]["template"]["spec"]["containers"][0]["env"]
    for name in ("EVERMATTER_CLOUD_READ_ENGINE", "EVERMATTER_READ_DOOR_READ_MEMORY",
                 "EVERMATTER_READ_DOOR_RECORD_MEMORY"):
        entry = next(entry for entry in serving_env if entry["name"] == name)
        unnamed = render_statefulset(ordinary_spec)
        unnamed["spec"]["template"]["spec"]["containers"][0]["env"].append(entry)
        result = dry_run(unnamed)
        assert result.returncode != 0 and "model settings supplied by the platform" in result.stderr, result.stderr

        configured = entry["value"]
        entry["value"] = "off" if configured != "off" else "on"
        result = dry_run(selected)
        assert result.returncode != 0 and "model settings supplied by the platform" in result.stderr, result.stderr
        entry["value"] = configured

    def named(entries, name):
        return next(entry for entry in entries if entry["name"] == name)

    def rebind(pod, name, **source):
        pod["volumes"][pod["volumes"].index(named(pod["volumes"], name))] = {"name": name, **source}

    serving = render_statefulset(spec)
    import_job = render_import_job(spec, import_item, "import", deadline_seconds=60, url="https://backup.example/import")
    export_upload = render_export_job(spec, export_item, UPLOAD, deadline_seconds=60,
                                      size=export_size(ARCHIVE_BOUND), part_urls=urls)
    # A retained media store gives the pack the Secret volume that one case below rebinds.
    export_pack = render_export_job(replace(spec, media_store_retained=True), export_item, PACK,
                                    deadline_seconds=60, size=export_size(ARCHIVE_BOUND), part_urls=urls)
    result = dry_run(export_pack)
    assert result.returncode == 0, result.stderr
    arbitrary_code = {"exec": {"command": ["sh", "-c", "echo arbitrary-code"]}}
    # A reader takes a setting under either prefix, so a name under the prefix the pod does not use is no harmless extra.
    other_cloud_cell = {"name": ("EXOMEM_" if spec.env_name("EXOMEM_CLOUD_CELL").startswith("EVERMATTER_")
                                 else "EVERMATTER_") + "CLOUD_CELL", "value": "0"}

    # Every change starts from an admitted manifest and alters one independently enforced field.
    # contain-cloud-controller-compromise D3: the closed template refuses each field that runs code, adds a
    # certificate authority or a DNS override, or rebinds a trust anchor, a cell identity or a volume source.
    for described, workload, edit, message in (
        ("working directory", backup, lambda pod, c: c.update(workingDir="/tmp"), "may not add process hooks"),
        ("writable root", backup, lambda pod, c: c["securityContext"].update(readOnlyRootFilesystem=False),
         "runtime identity and security contexts"),
        ("DNS policy", backup, lambda pod, c: pod.update(dnsPolicy="Default"), "expected containers, cluster DNS"),
        ("undeclared environment", backup,
         lambda pod, c: c["env"].append({"name": "UNDECLARED_SETTING", "value": "1"}), "declared environment"),
        ("repository swap", backup,
         lambda pod, c: named(c["env"], "RESTIC_REPOSITORY").update(
             value=f"s3:https://older-backup.example/older-backups/cells/{cell_id}"),
         "corresponding credentials"),
        ("claim swap", backup,
         lambda pod, c: named(pod["volumes"], "data")["persistentVolumeClaim"].update(claimName="another-claim"),
         "own cell storage"),
        ("argument swap", backup, lambda pod, c: c["command"].append("--undeclared-option"), "declared arguments"),
        # Code that runs inside the container.
        ("lifecycle hook", backup, lambda pod, c: c.update(lifecycle={"postStart": arbitrary_code}),
         "may not add process hooks"),
        ("exec probe on a Job", backup, lambda pod, c: c.update(livenessProbe=arbitrary_code),
         "fixed HTTP health probes"),
        ("exec probe on the serving container", serving, lambda pod, c: c.update(readinessProbe=arbitrary_code),
         "fixed HTTP health probes"),
        ("lifecycle hook on the init container", serving,
         lambda pod, c: pod["initContainers"][0].update(restartPolicy="Always", lifecycle={"preStop": arbitrary_code}),
         "may not add process hooks"),
        ("exec probe on the init container", serving,
         lambda pod, c: pod["initContainers"][0].update(restartPolicy="Always", startupProbe=arbitrary_code),
         "fixed HTTP health probes"),
        # Environment and process settings that the pod template adds around the pinned command.
        ("envFrom", backup, lambda pod, c: c.update(envFrom=[{"secretRef": {"name": "cell-object-store-key"}}]),
         "may not add process hooks"),
        ("service links", backup, lambda pod, c: pod.update(enableServiceLinks=True), "no service-link environment"),
        ("DNS config", backup, lambda pod, c: pod.update(dnsConfig={"nameservers": ["192.0.2.53"]}),
         "expected containers, cluster DNS"),
        # Kubernetes refuses this itself, before admission; the SubjectAccessReview below covers the other path.
        ("ephemeral container in a template", backup,
         lambda pod, c: pod.update(ephemeralContainers=[{"name": "debug", "image": spec.image, "command": ["sh"]}]),
         "ephemeral containers not allowed in pod template"),
        ("termination message path", backup, lambda pod, c: c.update(terminationMessagePath="/tmp/outcome"),
         "termination file"),
        ("termination message policy", backup, lambda pod, c: c.update(terminationMessagePolicy="FallbackToLogsOnError"),
         "termination file"),
        # A certificate authority comes in through an environment name that the allowlist never names.
        ("CA bundle on the serving container", serving,
         lambda pod, c: c["env"].append({"name": "REQUESTS_CA_BUNDLE", "value": "/tmp/ca.pem"}),
         "serving and init environment"),
        ("CA bundle on an export", export_upload,
         lambda pod, c: c["env"].append({"name": "AWS_CA_BUNDLE", "value": "/tmp/ca.pem"}),
         "declared environment and credential fields"),
        # Cloud mode switched off under the other prefix, once per kind of pod.
        ("other-prefix setting on the serving container", serving, lambda pod, c: c["env"].append(other_cloud_cell),
         "serving and init environment"),
        ("other-prefix setting on a restic Job", backup, lambda pod, c: c["env"].append(other_cloud_cell),
         "declared environment"),
        ("other-prefix setting on an import Job", import_job, lambda pod, c: c["env"].append(other_cloud_cell),
         "declared environment and credential fields"),
        # Trust anchors and the cell's own identity.
        ("proof key swap", serving,
         lambda pod, c: named(c["env"], spec.env_name("EXOMEM_CLOUD_PROOF_PUBLIC_KEY")).update(value=_public_key_pem()),
         "operator-pinned keys"),
        ("grant key swap", import_job,
         lambda pod, c: named(c["env"], spec.env_name("EXOMEM_CLOUD_GRANT_PUBLIC_KEY")).update(value=_public_key_pem()),
         "operator-pinned keys"),
        ("backup anchor swap", backup,
         lambda pod, c: named(c["env"], spec.env_name("EXOMEM_CLOUD_BACKUP_ENDPOINT")).update(value="https://attacker.example"),
         "locked-store coordinates"),
        ("cell ID of another namespace", backup,
         lambda pod, c: named(c["env"], spec.env_name("EXOMEM_CLOUD_CELL_ID")).update(value=_cell_id()),
         "cell ID must match its namespace"),
        # The command's one free token, then the sources behind each volume name.
        ("retention token", backup, lambda pod, c: c.update(command=[*c["command"][:7], "weekly", *c["command"][8:]]),
         "declared arguments"),
        ("data volume source", backup,
         lambda pod, c: rebind(pod, "data", emptyDir={}), "own cell storage"),
        ("serving data claim", serving,
         lambda pod, c: named(pod["volumes"], "data")["persistentVolumeClaim"].update(claimName="another-claim"),
         "own data"),
        ("export staging claim", export_pack,
         lambda pod, c: named(pod["volumes"], "data")["persistentVolumeClaim"].update(claimName="cell-data"),
         "own volume or staging claim"),
        ("export media Secret", export_pack,
         lambda pod, c: named(pod["volumes"], "media")["secret"].update(secretName=f"export-{'0' * 32}-verify-get"),
         "own volume or staging claim"),
    ):
        modified = copy.deepcopy(workload)
        pod = modified["spec"]["template"]["spec"]
        edit(pod, pod["containers"][0])
        result = dry_run(modified)
        assert result.returncode != 0 and message in result.stderr, (described, result.stderr)

    # An ephemeral container enters through its pod's subresource, which no template check sees. The controller's
    # RBAC grants only get and list on pods, so no verb reaches it.
    for verb in ("update", "patch"):
        result = _kubectl(k3s.name, ["auth", "can-i", verb, "pods", "--subresource=ephemeralcontainers",
                                    "--namespace", ordinary_spec.namespace, controller], check=False)
        assert result.stdout.strip() == "no", (verb, result.stdout, result.stderr)

    def update_hold():
        return _kubectl(k3s.name, [
            "annotate", "statefulset", "cell", "--namespace", registration_spec.namespace,
            "exomem.io/hold=upgrade", "--overwrite", "--dry-run=server", controller,
        ], check=False)

    # A hold can still clear its annotations while the installed template
    # awaits the next apply in either direction of the selection change.
    _apply_server_side(k3s.name, [render_statefulset(replace(registration_spec, import_registration_url=""))])
    result = update_hold()
    assert result.returncode == 0, result.stderr
    _apply_server_side(k3s.name, [registration_workload])
    _kubectl(k3s.name, ["label", "namespace", registration_spec.namespace, "exomem.io/import-registration-"])
    result = update_hold()
    assert result.returncode == 0, result.stderr
    denied = _kubectl(k3s.name, [
        "patch", "statefulset", "cell", "--namespace", registration_spec.namespace,
        "--type=merge", "--patch", '{"spec":{"replicas":1}}', "--dry-run=server", controller,
    ], check=False)
    assert denied.returncode != 0 and "exomem-cellctl-scope" in denied.stderr, denied.stderr

    # The closed rule lists the cell Secret's fields by hand. Every field render_secret
    # can write must pass it, or a new field would stop every cell's reconcile.
    media_endpoint = "http://10.0.0.5:8769"
    full_secret = render_secret(replace(
        spec, b2_key_id="key-id", b2_key_secret="key-secret", bearer_previous="previous",
        local_volume=True, backed_up=True, volume_passphrase="passphrase",
        media_edge_url=media_endpoint, media_edge_credential="credential", media_age_identity="identity",
        media_recipient="recipient", media_name_key=b"\0" * 32, media_key_version=1, media_max_object_bytes=1024,
        media_collector_url=media_endpoint, media_collector_credential="collector",
    ))
    result = dry_run(full_secret)
    assert result.returncode == 0, result.stderr
    full_secret["data"]["undeclared"] = "eA=="
    result = dry_run(full_secret)
    assert result.returncode != 0 and "declared fields of the cell credentials Secret" in result.stderr, result.stderr

    # With prewarm off, nothing pins a catalogue build's env or volumes, so closed
    # templates must refuse the role itself: a forged build could otherwise load
    # its own code from a Secret beside the writable vault.
    without_prewarm = _render_platform("templates/cellctl.yaml", settings=(
        *settings, "--set", "cellctl.cataloguePrewarm=false",
    ))
    _apply_server_side(k3s.name, [
        item for item in without_prewarm
        if item["kind"] == "ValidatingAdmissionPolicy" and item["metadata"]["name"] == "exomem-cellctl-scope"
    ])

    def scope_policy_settled():
        policy = json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy",
                                              "exomem-cellctl-scope", "-o=json"]).stdout)
        status = policy.get("status", {})
        return status.get("observedGeneration") == policy["metadata"]["generation"]

    _wait_for(scope_policy_settled, timeout=30, description="admission to load the policy without prewarm")
    forged_build = render_catalogue_build_job(spec, deadline_seconds=60, node=k3s.name)
    forged_pod = forged_build["spec"]["template"]["spec"]
    forged_pod["containers"][0].setdefault("env", []).append({"name": "PYTHONPATH", "value": "/run/forged"})
    forged_pod["containers"][0].setdefault("volumeMounts", []).append({"name": "forged", "mountPath": "/run/forged"})
    forged_pod.setdefault("volumes", []).append({"name": "forged", "secret": {"secretName": f"export-{'0' * 32}-verify-get"}})

    # Admission picks up a policy change asynchronously after its status settles, so the old
    # prewarm rule can refuse this first. Wait until the role rule is the one refusing.
    def refused_by_role():
        result = dry_run(forged_build)
        assert result.returncode != 0 and "must name the same operation" in result.stderr, result.stderr
        return True

    _wait_for(refused_by_role, timeout=30, description="the role rule to refuse a catalogue build without prewarm")
    assert dry_run(backup).returncode == 0

    # A previous SSA apply can leave this separate policy in place across a chart rollback.
    _apply_server_side(k3s.name, [registration_egress])
    compatibility = _render_platform("templates/cellctl.yaml", settings=(
        *settings,
        "--set", "cellOperations.allowProtectedImportRegistration=false",
        "--set", "cellOperations.enforcePodTemplates=false",
    ))
    _apply_server_side(k3s.name, [
        item for item in compatibility
        if item["kind"] == "ValidatingAdmissionPolicy" and item["metadata"]["name"] == "exomem-cellctl-scope"
    ])

    _wait_for(scope_policy_settled, timeout=30, description="admission to load the compatibility policy")
    # The settled status can precede admission's own reload, so the checks below could still run against the
    # policy without prewarm. Only the rolled-back policy, which has no role rule, admits the build again.
    rendered_build = render_catalogue_build_job(spec, deadline_seconds=60, node=k3s.name)
    _wait_for(lambda: dry_run(rendered_build).returncode == 0, timeout=30,
              description="the rolled-back policy to admit the rendered catalogue build again")
    assert dry_run(backup).returncode == 0
    result = dry_run(unrelated)
    assert result.returncode != 0 and "registration egress label" in result.stderr, result.stderr


def test_protected_export_admission_accepts_the_rendered_jobs_and_refuses_a_borrowed_credential(k3s: K3sCluster) -> None:
    """Only a protected export Job in a namespace that enrolment labelled takes the export worker account.

    Defect: admission lets a flaw in cellctl hand the executor credential to a Pod that is not one of the three
    export Jobs, aim it at another audience or CA, or label a namespace as enrolled, and so borrow the executor's
    authority over the staging bucket. The legacy export Jobs must stay admitted with the switch on."""
    from cellctl.manifests import render_namespace, render_network_policies

    from .test_platform_chart_headers import _public_key_pem

    proof_key, grant_key = _public_key_pem(), _public_key_pem()
    endpoint, staging_bucket = "https://backup.example", "cell-staging"
    cell_id, plain_cell_id = _cell_id(), _cell_id()
    model_env = {"EXOMEM_DISABLE_CLIP": "1"}
    settings = (
        *_export_chart_settings(endpoint, proof_key),
        "--set", "protectedExecutor.enabled=true",
        "--set-string", "protectedExecutor.image=" + STANDIN_REPOSITORY + "@sha256:" + "b" * 64,
        "--set-string", "protectedExecutor.substrateOrigin=https://substrate.example",
        "--set", "cellStorage.local.enabled=true",
        "--set", "cellStorage.local.reservations=false",
        "--set-json", f"cellOperations.grantPublicKeys={json.dumps([grant_key])}",
        "--set-json", f"cellctl.modelEnvironment={json.dumps(model_env)}",
        "--set-string", "cellData.backupBucketName=cell-backups",
        "--set-string", f"cellData.stagingBucketName={staging_bucket}",
        "--set-string", "cellctl.b2Endpoint=https://older-backup.example",
        "--set-string", "cellctl.b2BucketName=older-backups",
        "--set-json", _cell_repositories(STANDIN_REPOSITORY),
    )
    documents = _render_platform("templates/cellctl.yaml", settings=settings)
    _apply_server_side(k3s.name, [doc for doc in documents if doc["kind"] != "Deployment"])
    deployment = next(doc for doc in documents if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "cellctl")
    env = {entry["name"]: entry.get("value") for entry in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
    export_url = env["CELLCTL_EXPORT_EXECUTOR_URL"]
    assert export_url.endswith(EXPORT_PATH), export_url
    image = STANDIN_REPOSITORY + "@sha256:" + "a" * 64
    spec = CellManifestSpec(
        cell_id, image, 0, False, enforce_pod_templates=True, proof_public_key=proof_key, grant_public_key=grant_key,
        object_store_endpoint=endpoint, object_store_bucket=staging_bucket, model_env=model_env,
        job_egress_except=tuple(env["CELLCTL_JOB_EGRESS_EXCEPT"].split(",")),
        export_executor_url=export_url, protected_executor_namespace=env["CELLCTL_PROTECTED_EXECUTOR_NAMESPACE"],
    )
    # An unenrolled cell has no executor URL; the same URL here proves that the namespace label, not the Job's own
    # content, decides.
    plain_spec = replace(spec, cell_id=plain_cell_id)
    legacy_spec = replace(plain_spec, export_executor_url="")
    protected_namespace = render_namespace(spec)
    protected_namespace["metadata"]["labels"][PROTECTED_EXPORTS_LABEL] = "true"
    export_executor_policy = {
        name: next(policy for policy in render_network_policies(one) if policy["metadata"]["name"] == "export-executor")
        for name, one in (("protected", spec), ("plain", plain_spec))}
    _apply_server_side(k3s.name, [
        protected_namespace, render_namespace(plain_spec),
        *(policy for one in (spec, plain_spec) for policy in render_network_policies(one)
          if policy["metadata"]["name"] != "export-executor"),
    ])
    controller = "--as=system:serviceaccount:exomem-cloud:cellctl"

    def dry_run(document):
        return _kubectl(k3s.name, ["create", "--dry-run=server", "--filename=-", controller],
                        documents=[document], check=False)

    now = datetime.now(UTC)
    recipient = "age1" + "q" * 58  # the shape of an age recipient; nothing here encrypts to it
    protected_item = ExportRow(str(uuid.uuid4()), cell_id, "requested", now, recipient=recipient,
                               operation_grant="fixture.operation.grant")
    legacy_item = ExportRow(str(uuid.uuid4()), plain_cell_id, "requested", now, operation_grant="fixture.operation.grant",
                            archive_bytes=64, archive_sha256="a" * 64, archive_version_id="example-version")
    size = export_size(ARCHIVE_BOUND)
    protected = {phase: render_export_job(spec, protected_item, phase, deadline_seconds=60, size=size)
                 for phase in (PAUSE, UPLOAD, PACK)}
    legacy = [render_export_job(legacy_spec, legacy_item, phase, deadline_seconds=60, size=size,
                                part_urls=["https://backup.example/export?partNumber=1"] if phase == UPLOAD else [])
              for phase in (PAUSE, UPLOAD, PACK, VERIFY)]

    def policy_settled():
        policy = json.loads(_kubectl(k3s.name, ["get", "validatingadmissionpolicy",
                                              "exomem-cellctl-scope", "-o=json"]).stdout)
        status = policy.get("status", {})
        if status.get("observedGeneration") != policy["metadata"]["generation"] or "typeChecking" not in status:
            return False
        assert not status.get("typeChecking", {}).get("expressionWarnings"), status
        return dry_run(protected[PAUSE]).returncode == 0

    _wait_for(policy_settled, timeout=60, description="admission to accept the rendered protected pause")
    for operation in (*protected.values(), *legacy, export_executor_policy["protected"]):
        result = dry_run(operation)
        assert result.returncode == 0, (operation["metadata"]["name"], result.stderr)

    credential = "Only a protected export Job in a namespace that enrolment labelled"

    def authority_volume(job):
        return next(volume for volume in job["spec"]["template"]["spec"]["volumes"] if volume["name"] == "export-authority")

    def projection(job):
        return authority_volume(job)["projected"]["sources"]

    def audience(job):
        projection(job)[0]["serviceAccountToken"]["audience"] = "https://elsewhere.invalid" + EXPORT_PATH

    def authority(job):
        projection(job)[1]["configMap"]["name"] = "another-ca"

    def lifetime(job):
        projection(job)[0]["serviceAccountToken"]["expirationSeconds"] = 3600

    in_plain_namespace = render_export_job(plain_spec, replace(protected_item, cell_id=plain_cell_id), UPLOAD,
                                           deadline_seconds=60, size=size)
    # The credential on a Job that is no export step: the cell's own prepare Job, with the worker account added.
    borrowed = render_prepare_job(spec, node=k3s.name, image=image)
    borrowed["spec"]["template"]["spec"]["serviceAccountName"] = EXPORT_WORKER_ACCOUNT
    borrowed["spec"]["template"]["spec"].setdefault("volumes", []).append(copy.deepcopy(authority_volume(protected[PAUSE])))
    refused = [("another audience", audience, UPLOAD), ("another CA ConfigMap", authority, PACK),
               ("a longer token lifetime", lifetime, PAUSE)]
    for described, edit, phase in refused:
        changed = copy.deepcopy(protected[phase])
        edit(changed)
        result = dry_run(changed)
        assert result.returncode != 0 and credential in result.stderr, (described, result.stderr)
    for described, document in (("an enrolled namespace's absence", in_plain_namespace), ("a Job that is no export step", borrowed)):
        result = dry_run(document)
        assert result.returncode != 0 and credential in result.stderr, (described, result.stderr)

    # Enrolment labels a namespace; cellctl cannot, and cannot remove the label either.
    unlabelled = render_namespace(replace(spec, cell_id=_cell_id()))
    unlabelled["metadata"]["labels"][PROTECTED_EXPORTS_LABEL] = "true"
    result = dry_run(unlabelled)
    assert result.returncode != 0 and "Only the platform" in result.stderr, result.stderr
    for namespace, change in ((plain_spec.namespace, f"{PROTECTED_EXPORTS_LABEL}=true"),
                              (spec.namespace, f"{PROTECTED_EXPORTS_LABEL}-")):
        result = _kubectl(k3s.name, ["label", "--dry-run=server", "namespace", namespace, change, controller], check=False)
        assert result.returncode != 0 and "Only the platform" in result.stderr, (change, result.stderr)

    # The export egress policy is admitted only in an enrolled namespace, for the export Jobs, to the executor.
    result = dry_run(export_executor_policy["plain"])
    assert result.returncode != 0 and "may connect only its export Jobs" in result.stderr, result.stderr
    widened = copy.deepcopy(export_executor_policy["protected"])
    widened["spec"]["egress"][0]["ports"][0]["port"] = 443
    result = dry_run(widened)
    assert result.returncode != 0 and "may connect only its export Jobs" in result.stderr, result.stderr


# contain-cloud-controller-compromise D4: the protected executor on a real cluster. A restore worker gets a permission
# only when the journal, its Kubernetes identity and the Pod-to-disk chain that the executor reads from the API agree.
#
# This cluster has no CSI node plugin, and the chain ends at a CSI volume (a TopoLVM or a Hetzner one) that kubelet
# cannot mount without one, so no worker can start on a claim that the executor would grant. The granted path and each
# single-link divergence are proven in tests/test_cloud_restore_evidence.py, and the worker's mount check in
# tests/test_cloud_mount.py. This test proves what only a cluster shows: the executor's own RBAC reads the chain, a
# refusal reaches the worker and never reaches Substrate, cellctl's identity cannot write the chain, and Kubernetes
# holds a claim that a Pod uses.
#
# Stand-ins, each named once here:
# - Substrate is a small server run from the executor image. It records each request and answers 409; it signs nothing.
# - Postgres is a container, because the executor's Pod cannot reach this process's own database.
# - A claim is bound to a hostPath volume, which kubelet mounts. The journal holds a Hetzner identity for the claim's
#   own UIDs, as the executor's binding step would record from a Hetzner volume.
# - The restore-execution slice that creates the worker's ServiceAccount, its credential projection and its
#   NetworkPolicy is not part of this change, so each case creates those the way the chart's restore Job
#   pattern does (manifests.py, the import registration projection).
EXECUTOR_VALUES = yaml.safe_load((PLATFORM_CHART / "values.yaml").read_text(encoding="utf-8"))["protectedExecutor"]
EXECUTOR_NAMESPACE = EXECUTOR_VALUES["namespace"]
EXECUTOR_IMAGE_ENV = "CELLCTL_K3S_PROTECTED_EXECUTOR_IMAGE"
SCHEDULING_GATE = "exomem.test/journal-bound"
IMPOSTOR_ACCOUNT = "impostor"
OTHER_CLAIM = "other-data"
PVC_PROTECTION_FINALIZER = "kubernetes.io/pvc-protection"
# One provider volume ID per case: a binding is unique to its volume.
VOLUME_IDS = {"identity": "1001", "journal": "1002", "claim": "1003", "recreated": "1004", "protection": "1005",
              "serving": "1006", "export": "1007"}

SUBSTRATE_STANDIN = r'''
import http.server, json, ssl, time
from pathlib import Path

STATE = Path("/state")


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("content-length", "0")))
        with (STATE / "requests.jsonl").open("a") as log:
            log.write(json.dumps(json.loads(raw)) + "\n")
        self.send_response(409)
        self.send_header("content-length", "0")
        self.end_headers()


while not (STATE / "server.key").exists():
    time.sleep(0.2)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(STATE / "server.crt", STATE / "server.key")
server = http.server.ThreadingHTTPServer(("0.0.0.0", 443), Handler)
server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()
'''


def _rehearsal_pin(name: str) -> str:
    """A third-party image reference from the cloud rehearsal's one pinned list."""
    source = (REPO_ROOT / "infra/cloud-rehearsal/src/cloud_rehearsal/images.py").read_text(encoding="utf-8")
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and [t.id for t in node.targets if isinstance(t, ast.Name)] == [name]:
            return ast.literal_eval(node.value)
    raise AssertionError(f"the rehearsal pins no {name}")


def _secret(namespace: str, name: str, data: dict[str, str]) -> dict[str, Any]:
    return {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": namespace},
            "type": "Opaque", "stringData": data}


def _uid(k3s_name: str, kind: str, name: str, namespace: str | None = None) -> uuid.UUID:
    scope = [] if namespace is None else ["--namespace", namespace]
    return uuid.UUID(_kubectl(k3s_name, ["get", kind, name, *scope, "--output=jsonpath={.metadata.uid}"]).stdout.strip())


def _tls_answers(address: str, ca_pem: bytes) -> bool:
    context = ssl.create_default_context(cadata=ca_pem.decode("ascii"))
    with socket.create_connection((address, 443), timeout=3) as raw, context.wrap_socket(raw, server_hostname=address):
        return True


# Rule 11's message in templates/cellctl.yaml: the scenario expects cellctl's PV patch only where this rule renders.
@dataclass
class ProtectedExecutor:
    """What the scenario reads: the cluster, the stand-ins and the facts read off the chart."""

    k3s: K3sCluster
    storage: dict[str, Any]
    database: CellDatabase
    substrate_state: Path
    grant_public_key: str
    # Substrate's signing half, which only the export scenario uses to sign a grant that the executor accepts.
    grant_signer: ed25519.Ed25519PrivateKey
    executor_ca: str
    executor_url: str
    cellctl_namespace: str
    # Whether the chart renders admission rule 11, which confines cellctl's one PV patch, relocation's Retain step, to
    # the reclaim policy. The PV's CSI source is immutable, so that patch cannot repoint the chain.
    cellctl_retain_patch: bool
    created_namespaces: list[str]
    created_volumes: list[str]

    @property
    def permission_url(self) -> str:
        return self.executor_url + RESTORE_PERMISSION_PATH


def _install_cert_manager(k3s_name: str, documents: list[dict[str, Any]]) -> None:
    """cert-manager's CRDs, workloads and webhooks as the chart renders them, ready to admit the executor's Certificates."""
    crds = [doc for doc in documents if doc["kind"] == "CustomResourceDefinition"]
    rest = [doc for doc in documents if doc["kind"] != "CustomResourceDefinition"]
    _apply_server_side(k3s_name, crds)
    for crd in crds:
        _kubectl(k3s_name, ["wait", "--for=condition=Established", f"crd/{crd['metadata']['name']}", "--timeout=60s"])
    _apply_server_side(k3s_name, rest)
    for doc in rest:
        if doc["kind"] == "Deployment":
            _kubectl(k3s_name, ["rollout", "status", f"deployment/{doc['metadata']['name']}",
                                f"--namespace={doc['metadata']['namespace']}", "--timeout=300s"])
        elif doc["kind"] in ("ValidatingWebhookConfiguration", "MutatingWebhookConfiguration"):
            _wait_for_ca_bundle(k3s_name, doc["kind"].lower(), doc["metadata"]["name"])


def _wait_for_ca_bundle(k3s_name: str, kind: str, name: str) -> None:
    """The cainjector fills each webhook's CA bundle; a webhook without one cannot admit a Certificate."""
    _wait_for(lambda: _kubectl(k3s_name, ["get", kind, name, "--output=jsonpath={.webhooks[0].clientConfig.caBundle}"]
                               ).stdout.strip() != "", timeout=180, description=f"{kind}/{name} to carry its CA bundle")


def _print_executor_diagnostics(k3s_name: str, standin: str, state: Path) -> None:
    logs = _kubectl(k3s_name, ["logs", "deployment/" + IMPORT_EXECUTOR_NAME, f"--namespace={EXECUTOR_NAMESPACE}",
                               "--tail=80"], check=False)
    print(f"[executor] deployment/{IMPORT_EXECUTOR_NAME} log:\n{logs.stdout}{logs.stderr}")
    pods = _kubectl(k3s_name, ["get", "pods", "--all-namespaces", "--output=wide"], check=False)
    print(f"[executor] pods:\n{pods.stdout}{pods.stderr}")
    standin_logs = _run(["docker", "logs", standin], check=False)
    print(f"[executor] Substrate stand-in log:\n{standin_logs.stdout}{standin_logs.stderr}")
    requests_log = state / "requests.jsonl"
    print("[executor] Substrate stand-in requests:\n" + (requests_log.read_text() if requests_log.exists() else "none"))


def _delete_case_objects(env: ProtectedExecutor) -> None:
    for namespace in env.created_namespaces:
        _kubectl(env.k3s.name, ["delete", "namespace", namespace, "--wait=true", "--timeout=120s"], check=False)
    for volume in env.created_volumes:
        _kubectl(env.k3s.name, ["delete", "persistentvolume", volume, "--wait=false"], check=False)


def _export_chart_settings(endpoint: str, proof_key: str) -> tuple[str, ...]:
    """The chart values that allow owner exports: closed Pod templates and the staging bucket at `endpoint`.

    The chart requires the proof key to differ from the grant key."""
    from .test_platform_chart_headers import ARTIFACT_BROKER_ARGS

    return (
        *ARTIFACT_BROKER_ARGS,
        "--set", "cloudGateway.artifactTransportEnabled=true",
        "--set", "cellOperations.enforcePodTemplates=true",
        "--set", "cellOperations.allowProtectedExports=true",
        "--set", "operatorDeploy.enabled=true",
        "--set-string", "operatorDeploy.sourceRepository=example/standin",
        "--set-string", "operatorDeploy.registryReadSecretName=registry-read",
        "--set-string", "operatorDeploy.minimumRelease=1.2.3",
        "--set-json", f"cellOperations.proofPublicKeys={json.dumps([proof_key])}",
        "--set-string", f"cellData.endpoint={endpoint}",
        "--set-string", f"cellData.stagingBucketName={BUCKET_NAME}",
    )


@pytest.fixture
def protected_executor(
    k3s: K3sCluster, import_storage: dict[str, Any], tmp_path: Path,
) -> Iterator[ProtectedExecutor]:
    with _protected_executor(k3s, import_storage, tmp_path, exports=False) as env:
        yield env


@pytest.fixture
def protected_export_executor(
    k3s: K3sCluster, import_storage: dict[str, Any], tmp_path: Path,
) -> Iterator[ProtectedExecutor]:
    """The executor with owner exports allowed: the chart's staging settings and the staging key's Secret.

    A separate fixture keeps every other scenario on the chart it already proves."""
    with _protected_executor(k3s, import_storage, tmp_path, exports=True) as env:
        yield env


@contextmanager
def _protected_executor(
    k3s: K3sCluster, import_storage: dict[str, Any], tmp_path: Path, *, exports: bool,
) -> Iterator[ProtectedExecutor]:
    from .test_platform_chart_headers import _public_key_pem

    base_image = os.environ.get(EXECUTOR_IMAGE_ENV)
    if not base_image:
        pytest.skip(f"set {EXECUTOR_IMAGE_ENV} to the built protected executor image")
    work = tmp_path / "protected-executor"
    work.mkdir()
    with ExitStack() as stack:
        database_name = f"{k3s.name}-executor-db"
        _run(["docker", "run", "--detach", "--name", database_name, "--network", k3s.network,
              "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "--tmpfs", "/var/lib/postgresql/data",
              _rehearsal_pin("POSTGRES")])
        stack.callback(_run, ["docker", "rm", "--force", "--volumes", database_name], check=False)
        database_address = _container_ip(database_name)
        server = PostgresServer(host=database_address, port=5432,
                                admin_dsn=f"postgresql://postgres@{database_address}:5432/postgres")
        asyncio.run(_wait_ready(server.admin_dsn, timeout=90))
        asyncio.run(_bootstrap_roles(server.admin_dsn))
        database = CellDatabase(server=server, name=asyncio.run(_create_cell_db(server)))

        state = work / "substrate"
        state.mkdir()
        # The executor verifies Substrate's signature with this key's public half; the stand-in signs nothing, and
        # only the export scenario signs a grant with the private half.
        grant_signer = ed25519.Ed25519PrivateKey.generate()
        grant_public_key = grant_signer.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
        hmac_secret = secrets.token_urlsafe(32)
        standin = f"{k3s.name}-substrate"
        _run(["docker", "run", "--detach", "--name", standin, "--network", k3s.network, "--user", "0:0",
              "--mount", f"type=bind,src={state},dst=/state",
              "--entrypoint", "python", base_image, "-c", SUBSTRATE_STANDIN])
        stack.callback(_run, ["docker", "rm", "--force", standin], check=False)
        standin_address = _container_ip(standin)
        standin_ca, standin_certificate, standin_key = _disposable_tls(standin_address, name="Disposable Substrate")
        # The certificate lands first and the key last: the stand-in starts listening when the key appears.
        (state / "server.crt").write_bytes(standin_certificate)
        (state / "server.key.partial").write_bytes(standin_key)
        os.replace(state / "server.key.partial", state / "server.key")
        _wait_for(lambda: _tls_answers(standin_address, standin_ca), timeout=60,
                  description="the Substrate stand-in to answer over its certificate")

        # The executor trusts Substrate's CA as an image does, through its certificate bundle. Without that trust a call
        # to Substrate would fail before the stand-in could record it, so "Substrate was never asked" would prove nothing.
        trusted = f"cellctl-protected-executor-trust:{uuid.uuid4().hex[:12]}"
        _trusting_image(base_image, standin_ca, trusted, work / "executor-image")
        stack.callback(_run, ["docker", "image", "rm", trusted], check=False)
        executor_image = _import_image(k3s.name, trusted, repository="cellctl-import.test/exomem-protected-executor")

        api_address = _kubectl(k3s.name, ["get", "endpoints", "kubernetes",
                                          "--output=jsonpath={.subsets[0].addresses[0].ip}"]).stdout.strip()
        assert api_address, "the kubernetes Service has no endpoint"
        settings = (
            "--set", "protectedExecutor.enabled=true",
            "--set-string", f"protectedExecutor.image={executor_image}",
            "--set-string", f"protectedExecutor.substrateOrigin=https://{standin_address}",
            "--set-json", f'protectedExecutor.substrateEgressCidrs=["{standin_address}/32"]',
            "--set-json", "cellOperations.grantPublicKeys=" + json.dumps([grant_public_key]),
            "--set-json", f'edge.apiServerCidrs=["{api_address}/32"]',
            "--set-json", f'cellctl.databaseEgressCidrs=["{database_address}/32"]',
            # The cainjector fills the webhooks' CA bundles; the startup check needs a Job the scenario does not need.
            "--set", "cert-manager.cainjector.enabled=true", "--set", "cert-manager.startupapicheck.enabled=false",
            *(_export_chart_settings(import_storage["endpoint"], _public_key_pem()) if exports else ()),
        )
        print("[executor] installing cert-manager as the chart renders it")
        _install_cert_manager(k3s.name, _render_platform(settings=settings, prefixes=("charts/cert-manager/",)))

        chart = _render_platform("templates/protected-executor.yaml", settings=settings)
        # cellctl's own identity, as the chart renders it: the scenario asks the API what that identity may write.
        cellctl_documents = _render_platform("templates/cellctl.yaml", settings=settings)
        cellctl_namespace = next(doc["metadata"]["namespace"] for doc in cellctl_documents
                                 if doc["kind"] == "ServiceAccount" and doc["metadata"]["name"] == "cellctl")
        cellctl_identity = [
            doc for doc in cellctl_documents
            if (doc["kind"] == "Namespace" and doc["metadata"]["name"] == cellctl_namespace) or (
                doc["kind"] in ("ServiceAccount", "ClusterRole", "ClusterRoleBinding")
                and doc["metadata"]["name"] == "cellctl")]
        _apply_server_side(k3s.name, [doc for doc in chart if doc["kind"] == "Namespace"])
        _apply_server_side(k3s.name, [
            _secret(EXECUTOR_NAMESPACE, EXECUTOR_VALUES["databaseDsnSecretName"], {
                EXECUTOR_VALUES["databaseDsnSecretKey"]: database.dsn(role="exomem_executor")}),
            _secret(EXECUTOR_NAMESPACE, EXECUTOR_VALUES["restoreSecretName"], {
                EXECUTOR_VALUES["restoreSecretKey"]: hmac_secret}),
            # MinIO's one root credential plays the staging key that only the executor holds.
            *([_secret(EXECUTOR_NAMESPACE, EXECUTOR_VALUES["stagingSecretName"], {
                "keyId": MINIO_ACCESS_KEY, "applicationKey": MINIO_SECRET_KEY})] if exports else []),
        ])
        rest = [doc for doc in chart if doc["kind"] != "Namespace"]

        def applied() -> bool:
            _apply_server_side(k3s.name, rest)
            return True

        # cert-manager's webhook may still refuse the first Certificates; the apply is idempotent.
        _wait_for(applied, timeout=180, interval=5, description="cert-manager to admit the executor's Certificates")
        _apply_server_side(k3s.name, cellctl_identity)
        _kubectl(k3s.name, ["wait", "--for=condition=Ready", "certificate", "--all",
                            f"--namespace={EXECUTOR_NAMESPACE}", "--timeout=180s"])
        _kubectl(k3s.name, ["rollout", "status", f"deployment/{IMPORT_EXECUTOR_NAME}",
                            f"--namespace={EXECUTOR_NAMESPACE}", "--timeout=240s"])
        # The CA that signed the executor's serving certificate. A cell namespace's ConfigMap carries it to the worker.
        executor_ca = base64.b64decode(_kubectl(k3s.name, [
            "get", "secret", f"{IMPORT_EXECUTOR_NAME}-ca", f"--namespace={EXECUTOR_NAMESPACE}",
            "--output=jsonpath={.data.tls\\.crt}"]).stdout).decode("ascii")
        deployment = next(doc for doc in chart if doc["kind"] == "Deployment")
        executor_env = {item["name"]: item.get("value") for item in
                        deployment["spec"]["template"]["spec"]["containers"][0]["env"]}
        env = ProtectedExecutor(
            k3s=k3s, storage=import_storage, database=database, substrate_state=state,
            grant_public_key=grant_public_key, grant_signer=grant_signer, executor_ca=executor_ca,
            executor_url=executor_env["EVERMATTER_EXECUTOR_URL"],
            cellctl_namespace=cellctl_namespace, created_namespaces=[], created_volumes=[],
            # Expected only where admission confines it: a rendered grant without rule 11 is the defect. The rule is
            # found by the API field it constrains, so rewording its message does not break the scenario.
            cellctl_retain_patch=any(
                doc["kind"] == "ValidatingAdmissionPolicy" and any(
                    "object.spec.persistentVolumeReclaimPolicy == 'Retain'" in validation.get("expression", "")
                    for validation in doc["spec"].get("validations", []))
                for doc in cellctl_documents),
        )
        stack.callback(_delete_case_objects, env)
        stack.callback(lambda: _print_executor_diagnostics(k3s.name, standin, state))
        yield env


@dataclass
class RestoreCase:
    """One cell namespace with a claim, the journal's record of that claim's volume and an open restore."""

    spec: CellManifestSpec
    volume_id: str
    volume_name: str
    other_volume_name: str | None
    account_uid: uuid.UUID
    binding_id: uuid.UUID
    operation_id: str
    fence: WriterFence

    @property
    def namespace(self) -> str:
        return self.spec.namespace


@dataclass(frozen=True)
class WorkerResult:
    phase: str
    exit_code: int
    message: str
    pod_uid: uuid.UUID
    log: str


def _with_journals(dsn: str, work):
    """Run `work(pool)` on the executor role's own pool, which the journals' timeouts expect."""

    async def run():
        pool = await executor_pool(dsn)
        try:
            return await work(pool)
        finally:
            await pool.close()

    return asyncio.run(run())


def _bind_claim(env: ProtectedExecutor, spec: CellManifestSpec, claim_name: str, volume_name: str) -> None:
    """A claim in the cell namespace, bound to a hostPath volume that kubelet mounts."""
    _apply_server_side(env.k3s.name, [
        {"apiVersion": "v1", "kind": "PersistentVolume", "metadata": {"name": volume_name},
         "spec": {"capacity": {"storage": "200Mi"}, "accessModes": ["ReadWriteOnce"],
                  "persistentVolumeReclaimPolicy": "Retain", "storageClassName": "",
                  "hostPath": {"path": f"/tmp/{volume_name}", "type": "DirectoryOrCreate"},
                  "claimRef": {"namespace": spec.namespace, "name": claim_name}}},
        {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": claim_name, "namespace": spec.namespace},
         "spec": {"accessModes": ["ReadWriteOnce"], "storageClassName": "", "volumeName": volume_name,
                  "resources": {"requests": {"storage": "100Mi"}}}},
    ])
    _kubectl(env.k3s.name, ["wait", "--for=jsonpath={.status.phase}=Bound", f"pvc/{claim_name}",
                            f"--namespace={spec.namespace}", "--timeout=60s"])


def _stage_restore_case(env: ProtectedExecutor, case_name: str, *, other_claim: bool = False) -> RestoreCase:
    """A cell namespace whose claim is recorded in the journal under its own provider ID, with an open restore.

    `other_claim` adds a second claim in the namespace, which the journal does not record."""
    from cellctl.manifests import CellManifestSpec, render_namespace, render_network_policies

    k3s, volume_id = env.k3s, VOLUME_IDS[case_name]
    spec = CellManifestSpec(
        cell_id=_cell_id(), image=env.storage["image"], replicas=0, read_only=False, storage_class="local-path",
        local_volume=True, hold_started_at="2026-01-01T00:00:00+00:00",
    )
    volume = f"protected-{case_name}-{uuid.uuid4().hex[:8]}"
    other_volume = f"protected-{case_name}-other-{uuid.uuid4().hex[:8]}" if other_claim else None
    env.created_namespaces.append(spec.namespace)
    env.created_volumes.extend(name for name in (volume, other_volume) if name)
    # A pod in a labelled cell namespace is admitted only once the default-deny policy exists.
    _apply_server_side(k3s.name, [render_namespace(spec), *render_network_policies(spec)])
    _apply_server_side(k3s.name, [
        _secret(spec.namespace, "cell-credentials", {"backup-password": "k3s-test-password"}),
        _secret(spec.namespace, OBJECT_STORE_KEY_SECRET, {OBJECT_STORE_KEY_ID_FIELD: MINIO_ACCESS_KEY,
                                                           OBJECT_STORE_KEY_SECRET_FIELD: MINIO_SECRET_KEY}),
        *({"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": account, "namespace": spec.namespace}}
          for account in (WORKER_SERVICE_ACCOUNT, IMPOSTOR_ACCOUNT)),
        # Published by the restore-execution slice in production, which copies the executor's CA into the namespace.
        {"apiVersion": "v1", "kind": "ConfigMap",
         "metadata": {"name": IMPORT_EXECUTOR_CA_CONFIGMAP, "namespace": spec.namespace},
         "data": {"ca.pem": env.executor_ca}},
        {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
         "metadata": {"name": "restore-worker-to-executor", "namespace": spec.namespace},
         "spec": {"podSelector": {"matchLabels": {JOB_KIND_LABEL: JOB_KIND_RESTORE}}, "policyTypes": ["Egress"],
                  "egress": [{"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": EXECUTOR_NAMESPACE}},
                                      "podSelector": {"matchLabels": {"app.kubernetes.io/name": IMPORT_EXECUTOR_NAME}}}],
                              "ports": [{"protocol": "TCP", "port": IMPORT_EXECUTOR_PORT}]}]}},
    ])
    _bind_claim(env, spec, spec.pvc_name, volume)
    if other_volume:
        _bind_claim(env, spec, OTHER_CLAIM, other_volume)
    namespace_uid = _uid(k3s.name, "namespace", spec.namespace)
    claim_uid = _uid(k3s.name, "persistentvolumeclaim", spec.pvc_name, spec.namespace)
    volume_uid = _uid(k3s.name, "persistentvolume", volume)
    binding_id, operation_id = uuid.uuid4(), uuid.uuid4()

    async def record(pool):
        identity = VolumeIdentity("hetzner", volume_id, None, (), namespace_uid, claim_uid, volume_uid)
        assert await StorageBindingJournal(pool).create(spec.cell_id, binding_id, identity) is not None
        fence = await WriterFenceJournal(pool).open(
            writer_id=uuid.uuid4(), attempt_id=operation_id, cell_id=spec.cell_id, operation="restore",
            storage_binding_id=binding_id, permit_until=datetime.now(UTC) + timedelta(minutes=30),
        )
        assert fence is not None, "the journal opened no restore for the cell"
        return fence

    fence = _with_journals(env.database.dsn(role="exomem_executor"), record)
    return RestoreCase(
        spec=spec, volume_id=volume_id, volume_name=volume, other_volume_name=other_volume,
        binding_id=binding_id, operation_id=str(operation_id), fence=fence,
        account_uid=_uid(k3s.name, "serviceaccount", WORKER_SERVICE_ACCOUNT, spec.namespace),
    )


def _recreate_claim(env: ProtectedExecutor, case: RestoreCase) -> None:
    """Delete the case's claim and volume and create both again under the same names: new UIDs, the journal unchanged."""
    namespace = case.namespace
    _kubectl(env.k3s.name, ["delete", "persistentvolumeclaim", case.spec.pvc_name, f"--namespace={namespace}",
                            "--wait=true", "--timeout=60s"])
    _kubectl(env.k3s.name, ["delete", "persistentvolume", case.volume_name, "--wait=true", "--timeout=60s"])
    _bind_claim(env, case.spec, case.spec.pvc_name, case.volume_name)


def _worker_pod(env: ProtectedExecutor, case: RestoreCase, *, snapshot: str, service_account: str,
                claim_name: str) -> dict[str, Any]:
    """The restore Job's Pod as cellctl renders it, held by a scheduling gate and carrying what the restore-execution slice adds.

    That slice (not part of this change) adds the executor's address, the Pod UID and the projected credential, and
    runs the protected command; the gate lets the journal learn the Pod before the worker starts."""
    from cellctl.manifests import _cell_command, render_restore_job

    endpoint = env.storage["endpoint"]
    job = render_restore_job(case.spec, bucket_name=BUCKET_NAME, endpoint=endpoint, snapshot_id=snapshot,
                             backup_endpoint=endpoint, backup_bucket=BUCKET_NAME)
    template = copy.deepcopy(job["spec"]["template"])
    spec = template["spec"]
    container = spec["containers"][0]
    assert container["name"] == WORKER_CONTAINER
    # The protected command writes nothing under /data before its permission verifies, so it creates no scratch
    # directory there, and its temporary files go to the Pod's memory volume instead.
    container["command"] = _cell_command(["exomem", "cell-restore", "--snapshot", snapshot, "--operation-id",
                                          case.operation_id, "--protected"], scratch=False)
    container["env"] = [item for item in container["env"] if item["name"] != "TMPDIR"] + [
        {"name": "TMPDIR", "value": "/tmp"},
        {"name": RESTORE_EXECUTOR_URL_ENV, "value": env.permission_url},
        {"name": RESTORE_POD_UID_ENV, "valueFrom": {"fieldRef": {"apiVersion": "v1", "fieldPath": "metadata.uid"}}},
        {"name": GRANT_PUBLIC_KEY_ENV, "value": env.grant_public_key},
    ]
    container["volumeMounts"].append({"name": "authority", "mountPath": str(RESTORE_CREDENTIAL_DIR), "readOnly": True})
    spec["volumes"].append({"name": "authority", "projected": {"defaultMode": 0o440, "sources": [
        {"serviceAccountToken": {"audience": env.permission_url, "expirationSeconds": 600, "path": "token"}},
        {"configMap": {"name": IMPORT_EXECUTOR_CA_CONFIGMAP, "items": [{"key": "ca.pem", "path": "ca.pem"}]}},
    ]}})
    data = next(volume for volume in spec["volumes"] if volume["name"] == "data")
    data["persistentVolumeClaim"]["claimName"] = claim_name
    spec["serviceAccountName"] = service_account
    spec["schedulingGates"] = [{"name": SCHEDULING_GATE}]
    return {"apiVersion": "v1", "kind": "Pod", "spec": spec,
            "metadata": {"name": worker_pod_name(case.fence.writer_id), "namespace": case.namespace,
                         "labels": template["metadata"]["labels"]}}


def _run_worker(
    env: ProtectedExecutor, case: RestoreCase, snapshot: str, *, service_account: str = WORKER_SERVICE_ACCOUNT,
    journal_pod_uid: uuid.UUID | None = None, claim_name: str | None = None,
) -> WorkerResult:
    """Create the gated worker, record it in the journal, release it and wait for it to end."""
    k3s = env.k3s
    pod = _worker_pod(env, case, snapshot=snapshot, service_account=service_account,
                      claim_name=claim_name or case.spec.pvc_name)
    name = pod["metadata"]["name"]
    _kubectl(k3s.name, ["create", "--filename=-"], documents=[pod])
    pod_uid = _uid(k3s.name, "pod", name, case.namespace)
    bound = _with_journals(env.database.dsn(role="exomem_executor"), lambda pool: WriterFenceJournal(pool).bind_worker(
        case.fence, pod_uid=journal_pod_uid or pod_uid, account_uid=case.account_uid))
    assert bound is not None, "the journal refused to bind the worker"
    _kubectl(k3s.name, ["patch", "pod", name, f"--namespace={case.namespace}", "--type=json",
                        "--patch", '[{"op":"remove","path":"/spec/schedulingGates"}]'])

    def phase() -> str:
        return _kubectl(k3s.name, ["get", "pod", name, f"--namespace={case.namespace}",
                                   "--output=jsonpath={.status.phase}"]).stdout.strip()

    try:
        _wait_for(lambda: phase() in ("Succeeded", "Failed"), timeout=240, interval=2,
                  description=f"restore worker {name} to end")
    except AssertionError:
        described = _kubectl(k3s.name, ["describe", "pod", name, f"--namespace={case.namespace}"], check=False)
        print(f"[executor] worker did not end:\n{described.stdout}{described.stderr}")
        raise
    document = json.loads(_kubectl(k3s.name, ["get", "pod", name, f"--namespace={case.namespace}",
                                              "--output=json"]).stdout)
    terminated = document["status"]["containerStatuses"][0]["state"]["terminated"]
    log = _kubectl(k3s.name, ["logs", name, f"--namespace={case.namespace}"], check=False)
    return WorkerResult(phase=document["status"]["phase"], exit_code=terminated["exitCode"],
                        message=terminated.get("message", ""), pod_uid=pod_uid, log=log.stdout + log.stderr)


def _executor_outcomes(k3s_name: str, counter: str) -> dict[str, float]:
    """The executor's own count of one kind of request by outcome, read from inside its Pod."""
    source = f"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:{METRICS_PORT}/metrics', timeout=5).read().decode())"
    text = _kubectl(k3s_name, ["exec", f"--namespace={EXECUTOR_NAMESPACE}", f"deployment/{IMPORT_EXECUTOR_NAME}",
                               "--", "python", "-c", source]).stdout
    return {sample.labels["outcome"]: sample.value
            for family in text_string_to_metric_families(text) for sample in family.samples
            if sample.name == counter}


def _permission_outcomes(k3s_name: str) -> dict[str, float]:
    return _executor_outcomes(k3s_name, "evermatter_executor_restore_permission_total")


def _registration_outcomes(k3s_name: str) -> dict[str, float]:
    return _executor_outcomes(k3s_name, "evermatter_executor_import_registration_total")


def _substrate_requests(env: ProtectedExecutor) -> list[dict[str, Any]]:
    log = env.substrate_state / "requests.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _volume_is_empty(env: ProtectedExecutor, volume_name: str) -> bool:
    """Whether the hostPath directory behind a volume holds nothing, as the node's root sees it.

    kubelet creates the directory only when a Pod mounts the volume, so a volume that no worker
    reached has no directory at all, which also means nothing was written to it.
    """
    path = f"/tmp/{volume_name}"
    if _run(["docker", "exec", env.k3s.name, "test", "-e", path], check=False).returncode != 0:
        return True
    listing = _run(["docker", "exec", env.k3s.name, "ls", "-A", path])
    return listing.stdout.strip() == ""


def _hold_claim(env: ProtectedExecutor, case: RestoreCase, name: str) -> None:
    """A Pod that holds the case's claim open at /data and does nothing."""
    pod = _probe_pod(name, case.namespace, env.storage["image"])
    pod["spec"]["securityContext"] = {**pod["spec"]["securityContext"], "runAsUser": 10001, "runAsGroup": 10001,
                                      "fsGroup": 10001, "fsGroupChangePolicy": "OnRootMismatch"}
    pod["spec"]["containers"][0]["volumeMounts"] = [{"name": "data", "mountPath": WORKER_MOUNT_PATH}]
    pod["spec"]["volumes"] = [{"name": "data", "persistentVolumeClaim": {"claimName": case.spec.pvc_name}}]
    _kubectl(env.k3s.name, ["create", "--filename=-"], documents=[pod])
    _wait_pods_ready(env.k3s.name, case.namespace, name)


def _service_account(namespace: str, name: str) -> tuple[str, list[str]]:
    return (f"system:serviceaccount:{namespace}:{name}",
            ["system:serviceaccounts", f"system:serviceaccounts:{namespace}", "system:authenticated"])


def _may(api: k8s.ApiClient, identity: tuple[str, list[str]], verb: str, resource: str, *, group: str = "",
         subresource: str | None = None) -> bool:
    """Whether the API server's authorizer lets this identity do this, as `kubectl auth can-i` asks it."""
    user, groups = identity
    review = k8s.V1SubjectAccessReview(spec=k8s.V1SubjectAccessReviewSpec(
        user=user, groups=groups, resource_attributes=k8s.V1ResourceAttributes(
            group=group, resource=resource, subresource=subresource, verb=verb)))
    return bool(k8s.AuthorizationV1Api(api).create_subject_access_review(review).status.allowed)


# The objects between a worker's mount and the disk, each as (API group, resource, subresource) and the verbs that
# would let a holder repoint, forge or remove it. TopoLVM's LogicalVolume is its record of the disk behind a volume.
CHAIN_WRITES = (
    ("", "persistentvolumes", None, ("create", "update", "patch", "delete")),
    ("topolvm.io", "logicalvolumes", "status", ("update", "patch")),
    ("snapshot.storage.k8s.io", "volumesnapshotcontents", None, ("create", "update", "patch", "delete")),
    ("storage.k8s.io", "volumeattachments", None, ("create", "update", "patch", "delete")),
    ("", "pods", "exec", ("create",)),
)


def _assert_the_chain_cannot_be_written(env: ProtectedExecutor) -> None:
    """Defect: an identity that a compromised controller holds can write the objects the executor trusts.

    The admin identity is the positive control for the check itself. Claims are not listed: cellctl writes them, and
    admission (the claim and volume rules, covered by the admission tests in this file) confines what it may change. The
    same holds for cellctl's one volume patch, relocation's Retain step."""
    with _admin_api_client(env.k3s) as api:
        admin = ("system:admin", ["system:masters", "system:authenticated"])
        assert _may(api, admin, "create", "persistentvolumes"), "the check cannot see an allowed identity"
        for namespace, account, confined in (
            (env.cellctl_namespace, "cellctl", ["patch persistentvolumes"] if env.cellctl_retain_patch else []),
            (EXECUTOR_NAMESPACE, IMPORT_EXECUTOR_NAME, []),
        ):
            identity = _service_account(namespace, account)
            granted = [f"{verb} {resource}/{subresource}" if subresource else f"{verb} {resource}"
                       for group, resource, subresource, verbs in CHAIN_WRITES for verb in verbs
                       if _may(api, identity, verb, resource, group=group, subresource=subresource)]
            assert granted == confined, f"{namespace}/{account} may write the chain: {granted}"
        executor = _service_account(EXECUTOR_NAMESPACE, IMPORT_EXECUTOR_NAME)
        # What the executor reads, so the denials above are not an identity with no rights at all.
        for group, resource in (("", "namespaces"), ("", "pods"), ("", "persistentvolumeclaims"),
                                ("", "persistentvolumes"), ("topolvm.io", "logicalvolumes")):
            assert _may(api, executor, "get", resource, group=group), f"the executor may not read {resource}"


def _assert_a_claim_in_use_outlives_its_deletion(env: ProtectedExecutor) -> None:
    """Defect: a claim that a Pod still mounts is removed, so the chain the executor reads changes under a running worker.

    Kubernetes keeps such a claim until the last Pod that uses it is gone (StorageObjectInUseProtection)."""
    k3s = env.k3s
    case = _stage_restore_case(env, "protection")
    claim, namespace = case.spec.pvc_name, case.namespace

    def read_claim() -> dict[str, Any]:
        return json.loads(_kubectl(k3s.name, ["get", "persistentvolumeclaim", claim, f"--namespace={namespace}",
                                              "--output=json"]).stdout)

    assert PVC_PROTECTION_FINALIZER in read_claim()["metadata"]["finalizers"]
    _hold_claim(env, case, "holder")
    _kubectl(k3s.name, ["delete", "persistentvolumeclaim", claim, f"--namespace={namespace}", "--wait=false"])
    for _ in range(5):
        deleting = read_claim()
        assert deleting["metadata"].get("deletionTimestamp") and PVC_PROTECTION_FINALIZER in deleting["metadata"]["finalizers"]
        assert deleting["status"]["phase"] == "Bound"
        time.sleep(2)
    _kubectl(k3s.name, ["delete", "pod", "holder", f"--namespace={namespace}", "--wait=true"])
    _wait_for(lambda: _kubectl(k3s.name, ["get", "persistentvolumeclaim", claim, f"--namespace={namespace}"],
                               check=False).returncode != 0, timeout=60,
              description="the claim to go once its last Pod is gone")


def test_protected_executor_refuses_a_worker_that_the_api_chain_does_not_confirm(
    protected_executor: ProtectedExecutor,
) -> None:
    """The restore permission is refused to a worker that differs from the journal in one link, before Substrate is asked
    and before the worker writes anything to its volume. The executor's counters and Substrate's request log show where
    each refusal came from. Which link differs is proven per link by tests/test_cloud_restore_evidence.py: this cluster
    mounts no CSI volume, so the two claim cases end at the same API fact, a volume that is no provider volume."""
    env = protected_executor
    k3s = env.k3s
    before = _permission_outcomes(k3s.name)

    def assert_refused(case_name: str, *, other_claim: bool = False, recreate: bool = False, **worker: Any) -> None:
        nonlocal before
        case = _stage_restore_case(env, case_name, other_claim=other_claim)
        if recreate:
            _recreate_claim(env, case)
        result = _run_worker(env, case, secrets.token_hex(32), **worker)
        after = _permission_outcomes(k3s.name)
        assert (result.phase, result.exit_code, result.message) == ("Failed", 1, "RESTORE_PROTECTED_NOT_COMPLETE"), result
        assert after.get("refused", 0) - before.get("refused", 0) == 1, (case_name, before, after)
        assert after.get("granted", 0) == before.get("granted", 0), (case_name, before, after)
        assert [item for item in _substrate_requests(env) if item["operation_id"] == case.operation_id] == []
        assert all(_volume_is_empty(env, volume) for volume in (case.volume_name, case.other_volume_name) if volume)
        before = after

    # One link each: the Pod runs as another ServiceAccount; the journal knows another Pod; the Pod mounts a claim
    # that the journal does not record; the journal's claim was deleted and created again under the same name.
    assert_refused("identity", service_account=IMPOSTOR_ACCOUNT)
    assert_refused("journal", journal_pod_uid=uuid.uuid4())
    assert_refused("claim", other_claim=True, claim_name=OTHER_CLAIM)
    assert_refused("recreated", recreate=True)

    _assert_the_chain_cannot_be_written(env)
    _assert_a_claim_in_use_outlives_its_deletion(env)


def test_a_serving_pod_reaches_registration_and_unverifiable_storage_never_registers(
    protected_executor: ProtectedExecutor,
) -> None:
    """A real serving Pod's registration crosses the cluster to the executor and stops at the storage check.

    The Pod runs the source-built Cloud image from the StatefulSet that cellctl renders, with the platform's serving
    account, namespace label, NetworkPolicy and CA ConfigMap. Its registration client reaches the executor over TLS
    through the namespace CA and the NetworkPolicy, the executor has the API server review the kubelet-projected
    token, checks the proof of possession, reads the binding from the database and reads the Pod through its own RBAC.
    The claim is bound to a hostPath volume, which is no provider volume, so the executor refuses the storage and
    records no serving Pod. The registration stays outside the Pod's readiness.

    Stand-ins: the hostPath claim (this cluster has no CSI driver, so no claim here can pass the storage check; a
    successful registration and the rotation cases run on real PostgreSQL in test_executor_import_registration.py)
    and a Hetzner binding that the journal holds for the claim's own UIDs, as in the restore cases above."""
    from cellctl.manifests import (
        CellManifestSpec,
        render_namespace,
        render_network_policies,
        render_secret,
        render_statefulset,
    )

    from .test_platform_chart_headers import _public_key_pem

    env = protected_executor
    k3s = env.k3s
    before = _registration_outcomes(k3s.name)
    spec = CellManifestSpec(
        cell_id=_cell_id(), image=env.storage["image"], replicas=1, read_only=False,
        bearer_current="k3s-test-serving-bearer-padded-past-the-minimum", backup_password="k3s-test-password", volume_passphrase="k3s-test-passphrase",
        enforce_pod_templates=True, import_registration_url=env.executor_url + REGISTRATION_PATH,
        protected_executor_namespace=EXECUTOR_NAMESPACE, model_env={"EXOMEM_DISABLE_CLIP": "1"},
        # A cell that holds no gateway proof key never starts its registration client; production cells all hold one.
        proof_public_key=_public_key_pem(),
    )
    volume = f"protected-serving-{uuid.uuid4().hex[:8]}"
    env.created_namespaces.append(spec.namespace)
    env.created_volumes.append(volume)

    namespace = render_namespace(spec)
    namespace["metadata"]["labels"]["exomem.io/import-registration"] = "true"
    # A pod in a labelled cell namespace is admitted only once the default-deny policy exists.
    _apply_server_side(k3s.name, [namespace, *render_network_policies(spec)])
    _apply_server_side(k3s.name, [
        render_secret(spec),
        {"apiVersion": "v1", "kind": "ServiceAccount", "automountServiceAccountToken": False,
         "metadata": {"name": SERVING_SERVICE_ACCOUNT, "namespace": spec.namespace}},
        {"apiVersion": "v1", "kind": "ConfigMap",
         "metadata": {"name": IMPORT_EXECUTOR_CA_CONFIGMAP, "namespace": spec.namespace},
         "data": {"ca.pem": env.executor_ca}},
    ])
    _bind_claim(env, spec, spec.pvc_name, volume)
    # kubelet creates a hostPath directory as root, and it applies no group ownership to one: the cell's user needs it open.
    _run(["docker", "exec", k3s.name, "sh", "-c", f"mkdir -p /tmp/{volume} && chmod 0777 /tmp/{volume}"])
    namespace_uid = _uid(k3s.name, "namespace", spec.namespace)
    claim_uid = _uid(k3s.name, "persistentvolumeclaim", spec.pvc_name, spec.namespace)
    volume_uid = _uid(k3s.name, "persistentvolume", volume)

    async def enrol(pool):
        owner = await asyncpg.connect(env.database.dsn(role="substrate_owner"))
        try:
            tenant_id = uuid.uuid4()
            await owner.execute("INSERT INTO exomem_tenants(id) VALUES($1)", tenant_id)
            await owner.execute("INSERT INTO exomem_cloud_cells(cell_id,tenant_id,desired_state) VALUES($1,$2,'running')",
                                spec.cell_id, tenant_id)
        finally:
            await owner.close()
        binding_id = uuid.uuid4()
        identity = VolumeIdentity("hetzner", VOLUME_IDS["serving"], None, (), namespace_uid, claim_uid, volume_uid)
        assert await StorageBindingJournal(pool).create(spec.cell_id, binding_id, identity) is not None
        # The executor alone enrols a cell: the permanent legacy fence, its retirement, then the binding.
        for column, value in (("legacy_imports_fenced_at", "now()"), ("legacy_import_retirement_evidence_id", "gen_random_uuid()")):
            await pool.execute(f"UPDATE exomem_cloud_cells SET {column} = {value} WHERE cell_id = $1", spec.cell_id)
        await pool.execute("UPDATE exomem_cloud_cells SET import_storage_binding_id = $2 WHERE cell_id = $1",
                           spec.cell_id, binding_id)

    _with_journals(env.database.dsn(role="exomem_executor"), enrol)

    _apply_server_side(k3s.name, [render_statefulset(spec)])
    _wait_for(lambda: _kubectl(k3s.name, ["get", "pod", "cell-0", f"--namespace={spec.namespace}"], check=False).returncode == 0,
              timeout=60, description="the StatefulSet to create the serving Pod")
    try:
        _wait_pods_ready(k3s.name, spec.namespace, "cell-0")
    except AssertionError:
        described = _kubectl(k3s.name, ["describe", "pod", "cell-0", f"--namespace={spec.namespace}"], check=False)
        logs = _kubectl(k3s.name, ["logs", "cell-0", f"--namespace={spec.namespace}", "--all-containers"], check=False)
        print(f"[serving] the Pod did not become Ready:\n{described.stdout}{described.stderr}\n{logs.stdout}{logs.stderr}")
        raise

    def refused_storage() -> bool:
        return _registration_outcomes(k3s.name).get("storage_refused", 0) > before.get("storage_refused", 0)

    # The client waits up to 20 s before its first call and backs off 10 to 30 s after each answer but 200.
    _wait_for(refused_storage, timeout=180, interval=5, description="the executor to refuse the serving Pod's storage")
    after = _registration_outcomes(k3s.name)
    # Only a refusal of the storage is expected: the Pod was authenticated and live, and nothing was installed or
    # renewed. `storage_refused` rose, so the Pod checks passed and the executor reached the Pod's claim and volume.
    for outcome in ("refused", "pod_refused", "installed", "renewed", "conflict"):
        assert after.get(outcome, 0) == before.get(outcome, 0), (outcome, before, after)

    async def serving_pod():
        owner = await asyncpg.connect(env.database.dsn(role="substrate_owner"))
        try:
            return await owner.fetchrow(
                "SELECT import_serving_pod_uid, import_serving_registration_id FROM exomem_cloud_cells WHERE cell_id = $1",
                spec.cell_id)
        finally:
            await owner.close()

    assert dict(asyncio.run(serving_pod())) == {"import_serving_pod_uid": None, "import_serving_registration_id": None}


def _export_outcomes(k3s_name: str) -> dict[str, float]:
    return _executor_outcomes(k3s_name, "evermatter_executor_export_total")


def _age_recipient(image_tag: str) -> str:
    """A fresh age recipient from the image's own age-keygen. Nothing here decrypts, so the identity is dropped."""
    created = _run(["docker", "run", "--rm", "--network=none", "--entrypoint=age-keygen", image_tag]).stdout
    return next(line.removeprefix("# public key: ") for line in created.splitlines() if line.startswith("# public key: "))


def test_a_protected_export_of_a_stopped_cell_ends_at_the_storage_refusal(
    protected_export_executor: ProtectedExecutor,
) -> None:
    """A real pause Job's call crosses the cluster to the executor and stops at the storage check.

    The pause runs the source-built Cloud image from the Job that cellctl renders for a protected row, in a
    namespace with the platform's export worker account, label, NetworkPolicy and CA ConfigMap. Its admission call
    reaches the executor over TLS through the namespace CA and the NetworkPolicy. The executor has the API server
    review the projected token, verifies the grant that Substrate's key signed, reads the binding from the database
    and reads the Pod through its own RBAC. Both claims are bound to hostPath volumes, which are no provider volume,
    so the executor refuses the storage before the pause copies anything. The export fails and the cell stays
    stopped, with no object in the staging bucket.

    Stand-ins: the hostPath claims (this cluster has no CSI driver, so no claim here can pass the storage check; the
    admitted path runs in test_protected_export_publication.py), a Hetzner binding that the journal holds for the
    claim's own UIDs, and a pause Job applied directly. Cellctl's decision on a failed pause is proven in
    test_exports.py, so this case needs no volume provider to drive it."""
    from cellctl.manifests import render_namespace, render_network_policies, render_statefulset

    env = protected_export_executor
    k3s = env.k3s
    before = _export_outcomes(k3s.name)
    cell_id, export_id = _cell_id(), uuid.uuid4()
    spec = CellManifestSpec(
        cell_id=cell_id, image=env.storage["image"], replicas=0, read_only=False, enforce_pod_templates=True,
        export_executor_url=env.executor_url + EXPORT_PATH, protected_executor_namespace=EXECUTOR_NAMESPACE,
        grant_public_key=env.grant_public_key, model_env={"EXOMEM_DISABLE_CLIP": "1"},
    )
    data_volume, staging_volume = (f"protected-export-{kind}-{uuid.uuid4().hex[:8]}" for kind in ("data", "staging"))
    env.created_namespaces.append(spec.namespace)
    env.created_volumes.extend((data_volume, staging_volume))

    namespace = render_namespace(spec)
    namespace["metadata"]["labels"][PROTECTED_EXPORTS_LABEL] = "true"
    # A pod in a labelled cell namespace is admitted only once the default-deny policy exists.
    _apply_server_side(k3s.name, [namespace, *render_network_policies(spec)])
    # The stopped cell's StatefulSet exists at zero replicas, which is what the export must leave alone.
    _apply_server_side(k3s.name, [
        render_statefulset(spec),
        {"apiVersion": "v1", "kind": "ServiceAccount", "automountServiceAccountToken": False,
         "metadata": {"name": EXPORT_WORKER_ACCOUNT, "namespace": spec.namespace}},
        {"apiVersion": "v1", "kind": "ConfigMap",
         "metadata": {"name": IMPORT_EXECUTOR_CA_CONFIGMAP, "namespace": spec.namespace},
         "data": {"ca.pem": env.executor_ca}},
    ])
    _bind_claim(env, spec, spec.pvc_name, data_volume)
    _bind_claim(env, spec, staging_claim_name(str(export_id)), staging_volume)
    # kubelet creates a hostPath directory as root and applies no group ownership: the pause's user needs it open.
    for volume in (data_volume, staging_volume):
        _run(["docker", "exec", k3s.name, "sh", "-c", f"mkdir -p /tmp/{volume} && chmod 0777 /tmp/{volume}"])
    namespace_uid = _uid(k3s.name, "namespace", spec.namespace)
    claim_uid = _uid(k3s.name, "persistentvolumeclaim", spec.pvc_name, spec.namespace)
    volume_uid = _uid(k3s.name, "persistentvolume", data_volume)

    recipient = _age_recipient(env.storage["tag"])
    issued = int(time.time())
    grant = jwt.encode({
        "aud": GRANT_AUDIENCE, "iat": issued, "exp": issued + 3600, "jti": str(uuid.uuid4()), "tenant_id": str(uuid.uuid4()),
        "cell_id": cell_id, "operation": "export", "operation_id": str(export_id),
        "object_key": f"exports/{cell_id}/{export_id}.age", "recipient": recipient,
    }, env.grant_signer, algorithm="EdDSA", headers={"typ": "JWT"})

    async def enrol(pool):
        owner = await asyncpg.connect(env.database.dsn(role="substrate_owner"))
        try:
            tenant_id = uuid.uuid4()
            await owner.execute("INSERT INTO exomem_tenants(id) VALUES($1)", tenant_id)
            await owner.execute(
                "INSERT INTO exomem_cloud_cells(cell_id,tenant_id,desired_state,encrypted_exports_enrolled_at)"
                " VALUES($1,$2,'stopped',now())", cell_id, tenant_id)
            await owner.execute(
                "INSERT INTO exomem_cloud_exports(export_id,cell_id,recipient,operation_grant) VALUES($1,$2,$3,$4)",
                export_id, cell_id, recipient, grant)
        finally:
            await owner.close()
        identity = VolumeIdentity("hetzner", VOLUME_IDS["export"], None, (), namespace_uid, claim_uid, volume_uid)
        assert await StorageBindingJournal(pool).create(cell_id, uuid.uuid4(), identity) is not None

    _with_journals(env.database.dsn(role="exomem_executor"), enrol)

    item = ExportRow(str(export_id), cell_id, "requested", datetime.now(UTC), recipient=recipient, operation_grant=grant)
    pause = render_export_job(spec, item, PAUSE, deadline_seconds=600, size=export_size(ARCHIVE_BOUND))
    job = pause["metadata"]["name"]
    _apply_server_side(k3s.name, [pause])

    def refused_storage() -> bool:
        return _export_outcomes(k3s.name).get("storage_refused", 0) > before.get("storage_refused", 0)

    def job_failed() -> bool:
        failed = _kubectl(k3s.name, ["get", "job", job, f"--namespace={spec.namespace}",
                                     "--output=jsonpath={.status.failed}"]).stdout.strip()
        return failed not in ("", "0")

    try:
        _wait_for(refused_storage, timeout=240, interval=5, description="the executor to refuse the pause's storage")
        _wait_for(job_failed, timeout=120, interval=3, description="the pause Job to fail on the refusal")
    except AssertionError:
        _print_job_diagnostics(k3s.name, spec.namespace, "export")
        for args in (["describe", "pods"], ["logs", f"job/{job}", "--all-containers"]):
            diagnostics = _kubectl(k3s.name, [*args, "--namespace", spec.namespace], check=False)
            print(f"[export] pause diagnostics:\n{diagnostics.stdout}{diagnostics.stderr}")
        raise
    after = _export_outcomes(k3s.name)
    # The Pod was authenticated, its grant verified and its Pod live: only the storage was refused. The executor answers
    # "unavailable" or "busy" with a retry hint while kubelet still reports the container as not running, so those are
    # tolerated; every final answer but the storage refusal would mean the case stopped earlier in the chain.
    risen = {outcome for outcome, count in after.items() if count > before.get(outcome, 0)}
    assert "storage_refused" in risen and not risen - {"storage_refused", "unavailable", "busy"}, (before, after)

    # The stopped cell stayed stopped: the StatefulSet is at zero replicas and no runtime Pod exists.
    workload = json.loads(_kubectl(k3s.name, ["get", "statefulset", "cell", f"--namespace={spec.namespace}",
                                              "--output=json"]).stdout)
    assert workload["spec"]["replicas"] == 0 and not workload["status"].get("replicas"), workload["status"]
    runtime = json.loads(_kubectl(k3s.name, ["get", "pods", f"--namespace={spec.namespace}",
                                             f"--selector=!{JOB_KIND_LABEL}", "--output=json"]).stdout)["items"]
    assert runtime == []
    # No attempt began, so nothing reached the staging bucket: no version, delete marker or open upload.
    staged = env.storage["client"]
    assert not staged.list_object_versions(Bucket=BUCKET_NAME).get("Versions")
    assert not staged.list_multipart_uploads(Bucket=BUCKET_NAME).get("Uploads")
