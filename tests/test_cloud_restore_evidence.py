"""The executor's mounted-storage evidence (contain-cloud-controller-compromise D4, "Mounted storage evidence").

An in-process observer behind `httpx.ASGITransport` stands in for the node daemon, except where a test says
that it uses real TLS sockets or a real mount namespace. Kubernetes is a mock transport.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import socket
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from exomem.cloud_mount import MountFingerprint
from exomem.cloud_node_observation import (
    HetznerBinding,
    Observation,
    ObservationRequest,
    ProcessIdentity,
    TopoLvmBinding,
)
from exomem.cloud_node_observer import CrictlRuntime, NodeObserver, asgi_app
from exomem.cloud_restore_evidence import ExpectedMount, MountEvidenceReader, observer_tls_context
from exomem.cloud_restore_executor import PermissionRefused, PermissionUnavailable, WorkerNames
from tests._cloud_node import (
    CONTAINER_ID,
    Sysfs,
    container_mounts,
    crictl_inspect,
    fake_crictl,
    fake_lvs,
    lvm_uuid,
    volume,
)
from tests.test_cloud_restore_executor import WORKER_TOKEN, Journal, Substrate, _issuer, _request
from tests.test_cloud_restore_executor import Fence as JournalFence

REAL_BOOT = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
ANOTHER_BOOT = "0b4e9a53-1c3d-4f7e-8a21-7d5c9e1f2a34"
SANDBOX = "5" * 64
FINGERPRINT = MountFingerprint(mount_id="9000000000", device_major=8, device_minor=16, inode="2", read_only=False)
HETZNER = HetznerBinding(kind="hetzner", volume_id="1234", device_path="/dev/disk/by-id/scsi-0HC_Volume_1234")
EXPECTED = ExpectedMount(mount_path="/data", read_only=False, binding=HETZNER)


@dataclass(frozen=True)
class Fence:
    worker_pod_uid: UUID | None = field(default_factory=uuid4)
    writer_id: UUID = field(default_factory=uuid4)
    attempt_id: UUID = field(default_factory=uuid4)
    cell_id: str = "cellabcdefgh2345"
    fence_generation: int = 4
    storage_binding_id: UUID = field(default_factory=uuid4)
    worker_account_uid: UUID | None = field(default_factory=uuid4)


def _kubernetes(pods: dict[str, tuple[UUID | None, str]], *, boots: dict[str, str] | None = None,
                running: bool = True) -> httpx.AsyncClient:
    """Pods by name -> (UID, node). Each node reports `boots[node]`, by default this host's boot."""
    boots = boots or {}

    def answer(request: httpx.Request) -> httpx.Response:
        *_, kind, name = request.url.path.split("/")
        if kind == "nodes":
            return httpx.Response(200, json={"metadata": {"name": name},
                                             "status": {"nodeInfo": {"bootID": boots.get(name, REAL_BOOT)}}})
        uid, node = pods[name]
        state = {"running": {"startedAt": "2026-12-04T08:00:00Z"}} if running else {"waiting": {"reason": "ContainerCreating"}}
        return httpx.Response(200, json={
            "metadata": {"name": name, "uid": str(uid)}, "spec": {"nodeName": node},
            "status": {"containerStatuses": [{"name": "restore", "containerID": f"containerd://{CONTAINER_ID}", "state": state}]},
        })

    return httpx.AsyncClient(base_url="https://kubernetes.example", transport=httpx.MockTransport(answer))


def _node_observer(tmp_path: Path, fence: Fence, **changes) -> NodeObserver:
    """A node whose mount sits on a Hetzner volume attached as sdb; its runtime reports the worker's container."""
    sysfs = Sysfs(tmp_path)
    sysfs.device("sdb", 8, 16)
    sysfs.attach(1234, "sdb")
    values = {"node_name": "node-a", "runtime": CrictlRuntime(fake_crictl(tmp_path, crictl_inspect(pid=4242, pod_uid=str(fence.worker_pod_uid)))),
              "dev_root": sysfs.dev, "sys_root": sysfs.sys, "process_start": lambda pid: 777,
              "read_mount": lambda pid, path: FINGERPRINT} | changes
    return NodeObserver(**values)


async def _observer_url(node: str) -> str:
    return f"https://observer.{node}"


def _reader(app, fence: Fence, *, expected: ExpectedMount = EXPECTED, kubernetes: httpx.AsyncClient | None = None,
            observer: httpx.AsyncClient | None = None, observer_url=_observer_url,
            **limits) -> MountEvidenceReader:
    async def expectation(_fence) -> ExpectedMount:
        return expected

    return MountEvidenceReader(
        kubernetes_api=kubernetes or _kubernetes({"restore-job": (fence.worker_pod_uid, "node-a")}),
        observer=observer or httpx.AsyncClient(transport=httpx.ASGITransport(app=app)),
        observer_url=observer_url,
        worker_names=lambda _fence: WorkerNames("cell-example", "restore", "restore-job"),
        container="restore", expected=expectation, **limits,
    )


def test_evidence_is_the_mount_that_the_node_reports_for_the_admitted_worker(tmp_path: Path) -> None:
    fence = Fence()

    evidence = asyncio.run(_reader(asgi_app(_node_observer(tmp_path, fence)), fence)(fence))

    assert (evidence.physical_device_id, evidence.fingerprint) == ("hetzner:1234", FINGERPRINT)


def test_a_pod_that_replaced_the_admitted_worker_under_its_name_is_refused(tmp_path: Path) -> None:
    fence = Fence()
    kubernetes = _kubernetes({"restore-job": (uuid4(), "node-a")})

    with pytest.raises(PermissionRefused, match="another Pod"):
        asyncio.run(_reader(asgi_app(_node_observer(tmp_path, fence)), fence, kubernetes=kubernetes)(fence))


def test_a_worker_that_has_no_running_container_yet_leaves_the_request_pending(tmp_path: Path) -> None:
    fence = Fence()
    kubernetes = _kubernetes({"restore-job": (fence.worker_pod_uid, "node-a")}, running=False)

    with pytest.raises(PermissionUnavailable, match="not running"):
        asyncio.run(_reader(asgi_app(_node_observer(tmp_path, fence)), fence, kubernetes=kubernetes)(fence))


@pytest.mark.parametrize("disagreement", ["another boot", "another node"])
def test_a_node_that_does_not_match_what_kubernetes_reports_is_refused(tmp_path: Path, disagreement: str) -> None:
    # The node daemon's reply names the node and boot it ran on; Kubernetes names the node the Pod was bound to.
    fence = Fence()
    boots = {"node-a": ANOTHER_BOOT} if disagreement == "another boot" else {}
    pods = {"restore-job": (fence.worker_pod_uid, "node-b" if disagreement == "another node" else "node-a")}
    kubernetes = _kubernetes(pods, boots=boots)

    with pytest.raises(PermissionRefused, match="does not match"):
        asyncio.run(_reader(asgi_app(_node_observer(tmp_path, fence)), fence, kubernetes=kubernetes)(fence))


def _replying(change: dict):
    """An observer that answers every request with a valid reply, changed in one field."""
    async def app(scope, receive, send) -> None:
        request = ObservationRequest.model_validate_json((await receive())["body"])
        reply = Observation(
            challenge=request.challenge, node_name="node-a", boot_id=REAL_BOOT, pod_uid=request.pod_uid, sandbox_id=SANDBOX,
            container_id=request.container_id, process=ProcessIdentity(pid=4242, start_ticks=777), mount_path=request.mount_path,
            fingerprint=FINGERPRINT, binding=request.binding, physical_device_id=request.binding.physical_device_id,
        )
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": reply.model_copy(update=change).model_dump_json().encode()})

    return app


@pytest.mark.parametrize(
    "change",
    [
        {"challenge": "cd" * 16},
        {"container_id": "d" * 64},
        {"fingerprint": FINGERPRINT.model_copy(update={"read_only": True})},
        {"binding": HetznerBinding(kind="hetzner", volume_id="9999", device_path="/dev/disk/by-id/scsi-0HC_Volume_9999")},
        {"physical_device_id": "topolvm:" + lvm_uuid("c")},
    ],
    ids=["a replayed challenge", "another container", "another mode", "another volume", "another provider's device"],
)
def test_a_reply_that_differs_from_the_expectation_is_refused(change: dict) -> None:
    fence = Fence()

    with pytest.raises(PermissionRefused, match="does not match"):
        asyncio.run(_reader(_replying(change), fence)(fence))


def test_a_dead_node_does_not_take_the_capacity_that_a_healthy_node_needs() -> None:
    pods = {f"worker-a{index}": (uuid4(), "node-a") for index in range(6)} | {"worker-b": (uuid4(), "node-b")}
    fences = {name: Fence(worker_pod_uid=uid) for name, (uid, _) in pods.items()}
    by_uid = {fence.worker_pod_uid: name for name, fence in fences.items()}
    in_flight = {"node-a": 0, "node-b": 0}
    peak = {"node-a": 0}

    async def app(scope, receive, send) -> None:
        node = "node-a" if dict(scope["headers"])[b"host"] == b"observer.node-a" else "node-b"
        in_flight[node] += 1
        peak["node-a"] = max(peak["node-a"], in_flight["node-a"])
        try:
            if node == "node-a":
                await asyncio.Event().wait()  # the node never answers
            await _replying({"node_name": "node-b"})(scope, receive, send)
        finally:
            in_flight[node] -= 1

    async def expectation(_fence) -> ExpectedMount:
        return EXPECTED

    reader = MountEvidenceReader(
        kubernetes_api=_kubernetes(pods, boots={"node-b": REAL_BOOT}),
        observer=httpx.AsyncClient(transport=httpx.ASGITransport(app=app)),
        observer_url=_observer_url,
        worker_names=lambda fence: WorkerNames("cell-example", "restore", by_uid[fence.worker_pod_uid]),
        container="restore", expected=expectation, total_limit=3, per_node_limit=2, deadline_seconds=1.0,
    )

    async def run() -> tuple[list[object], object, float]:
        dead = [asyncio.ensure_future(reader(fence)) for name, fence in fences.items() if name != "worker-b"]
        await asyncio.sleep(0.1)  # node-a's requests already hold or await everything that node-a may have
        started = asyncio.get_running_loop().time()
        healthy = await reader(fences["worker-b"])
        answered_in = asyncio.get_running_loop().time() - started
        return await asyncio.gather(*dead, return_exceptions=True), healthy, answered_in

    dead, healthy, answered_in = asyncio.run(run())

    assert healthy.fingerprint == FINGERPRINT
    assert answered_in < 0.5, "the healthy node waited for the dead node's requests to time out"
    assert all(isinstance(result, PermissionUnavailable) for result in dead)
    assert peak["node-a"] == 2, "a node must hold only its own share of the capacity"


def test_a_node_share_that_is_not_smaller_than_the_whole_is_rejected() -> None:
    with pytest.raises(ValueError, match="smaller than the whole"):
        _reader(_replying({}), Fence(), total_limit=2, per_node_limit=2)


# --- real TLS sockets ----------------------------------------------------------------------------------------


def _certificate(name: str, issuer: tuple[x509.Name, ec.EllipticCurvePrivateKey] | None, *, dns: str | None = None):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    signer_name, signer_key = issuer or (subject, key)
    now = datetime.datetime.now(datetime.UTC)
    builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(signer_name).public_key(key.public_key())
               .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
               .not_valid_after(now + datetime.timedelta(hours=1))
               .add_extension(x509.BasicConstraints(ca=issuer is None, path_length=None), critical=True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer_key.public_key()), critical=False))
    if issuer is None:
        builder = builder.add_extension(x509.KeyUsage(
            digital_signature=False, content_commitment=False, key_encipherment=False, data_encipherment=False,
            key_agreement=False, key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
    if dns:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(dns)]), critical=False)
    return key, builder.sign(signer_key, hashes.SHA256()), subject


def _write(directory: Path, name: str, key, certificate) -> tuple[str, str]:
    (directory / f"{name}.key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (directory / f"{name}.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    return str(directory / f"{name}.pem"), str(directory / f"{name}.key")


class Pki:
    def __init__(self, directory: Path) -> None:
        ca_key, ca_certificate, ca_name = _certificate("observer CA", None)
        self.ca, _ = _write(directory, "ca", ca_key, ca_certificate)
        self.server = {node: _write(directory, f"server-{node}", *_certificate(node, (ca_name, ca_key), dns=node)[:2]) for node in ("node-a", "node-b")}
        self.executor = _write(directory, "executor", *_certificate("executor", (ca_name, ca_key))[:2])


@asynccontextmanager
async def _tls_node(pki: Pki, observer: NodeObserver, *, certificate_of: str = "node-a") -> AsyncIterator[int]:
    """The observer behind uvicorn on a loopback socket, serving `certificate_of`'s certificate and requiring a client one."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    certificate, key = pki.server[certificate_of]
    server = uvicorn.Server(uvicorn.Config(
        asgi_app(observer), ssl_certfile=certificate, ssl_keyfile=key, ssl_ca_certs=pki.ca,
        ssl_cert_reqs=ssl.CERT_REQUIRED, log_level="error", lifespan="on",
    ))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield listener.getsockname()[1]
    finally:
        server.should_exit = True
        await task


@asynccontextmanager
async def _over_tls(port: int, fence: Fence, context: ssl.SSLContext) -> AsyncIterator[MountEvidenceReader]:
    # The address is the loopback socket; the certificate must still name the assigned node. The client closes
    # before the server stops, or the server waits for the idle connection.
    async def loopback(_node: str) -> str:
        return f"https://127.0.0.1:{port}"

    async with httpx.AsyncClient(verify=context) as client:
        yield _reader(None, fence, observer=client, observer_url=loopback)


def test_the_executor_and_the_node_authenticate_each_other_over_tls(tmp_path: Path) -> None:
    pki, fence = Pki(tmp_path), Fence()
    context = observer_tls_context(ca_file=pki.ca, cert_file=pki.executor[0], key_file=pki.executor[1])

    async def run():
        async with _tls_node(pki, _node_observer(tmp_path, fence)) as port:
            async with _over_tls(port, fence, context) as reader:
                return await reader(fence)

    assert asyncio.run(run()).fingerprint == FINGERPRINT


def test_a_client_without_the_executors_certificate_is_not_answered(tmp_path: Path) -> None:
    pki, fence = Pki(tmp_path), Fence()
    anonymous = ssl.create_default_context(cafile=pki.ca)

    async def run():
        async with _tls_node(pki, _node_observer(tmp_path, fence)) as port:
            async with _over_tls(port, fence, anonymous) as reader:
                return await reader(fence)

    with pytest.raises(PermissionUnavailable, match="could not be reached"):
        asyncio.run(run())


def test_another_nodes_certificate_does_not_authenticate_the_assigned_node(tmp_path: Path) -> None:
    pki, fence = Pki(tmp_path), Fence()
    context = observer_tls_context(ca_file=pki.ca, cert_file=pki.executor[0], key_file=pki.executor[1])

    async def run():
        async with _tls_node(pki, _node_observer(tmp_path, fence), certificate_of="node-b") as port:
            async with _over_tls(port, fence, context) as reader:
                return await reader(fence)

    with pytest.raises(PermissionUnavailable, match="could not be reached"):
        asyncio.run(run())


# --- the whole path, with a real process in a real mount namespace -----------------------------------------------


def test_the_issuer_signs_the_mount_that_the_container_process_holds(tmp_path_factory: pytest.TempPathFactory) -> None:
    tmp_path = tmp_path_factory.mktemp("node")
    journal_fence = JournalFence()
    journal, substrate = Journal(journal_fence), Substrate()
    with container_mounts(tmp_path / "container") as container:
        device = container.mounts["w"]
        sysfs = Sysfs(tmp_path)
        sysfs.lv("dm-0", device.device_major, device.device_minor, "c")
        observer = NodeObserver(
            node_name="node-a",
            runtime=CrictlRuntime(fake_crictl(tmp_path, crictl_inspect(pid=container.pid, pod_uid=str(journal_fence.worker_pod_uid)))),
            lvs_argv=fake_lvs(tmp_path, volume("c", "pvc-restore", major=device.device_major, minor=device.device_minor)),
            sys_root=sysfs.sys, dev_root=sysfs.dev,
        )
        expected = ExpectedMount(
            mount_path=container.rw, read_only=False,
            binding=TopoLvmBinding(kind="topolvm", physical_uuid=lvm_uuid("c"), origins=()),
        )
        reader = _reader(asgi_app(observer), journal_fence, expected=expected, kubernetes=_kubernetes(
            {"restore-job": (journal_fence.worker_pod_uid, "node-a")}))
        issuer = dataclasses.replace(_issuer(journal, substrate), mount_evidence=reader)

        receipt = asyncio.run(issuer.issue(_request(journal_fence), WORKER_TOKEN))

        # The permission carries the mount as the worker itself measures it inside its namespace.
        signed = jwt.decode(receipt, options={"verify_signature": False})["destination"]
        assert signed["fingerprint"] == container.mounts["w"].model_dump(mode="json")
        assert signed["physical_device_id"] == f"topolvm:{lvm_uuid('c')}"

        # The read-only bind of the same device and root inode is another mount, and the destination must be writable.
        read_only = expected._replace(mount_path=container.ro)
        with pytest.raises(PermissionRefused, match="does not match"):
            asyncio.run(_reader(asgi_app(observer), journal_fence, expected=read_only, kubernetes=_kubernetes(
                {"restore-job": (journal_fence.worker_pod_uid, "node-a")}))(journal_fence))
