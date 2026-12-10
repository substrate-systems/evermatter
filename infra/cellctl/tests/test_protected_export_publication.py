"""A protected export from the cell volume to a verified, decryptable download, with the real pieces in between.

The three phases run as `docker run` of the source-built Cloud image, with the argv, environment, mounts and
credential layout that cellctl's `render_export_job` renders. The executor's routes run over TLS in this process,
over a real versioned MinIO bucket and a real Substrate schema with the executor's database role. The one stand-in is
Kubernetes: recorded documents of the cell and its Pods, and a TokenReview that names whichever Pod holds a token,
because a K3s cluster has no CSI driver in CI. The live K3s case proves the platform's own admission and refusals.

Skipped unless CELLCTL_K3S_IMPORT_IMAGE names the source-built Cloud image and Docker runs. The workflow's
"Protected export publication" step fails when this file is skipped.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import shutil
import socket
import ssl
import subprocess
import time
import zipfile
from base64 import b32encode, b64encode
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import asyncpg
import httpx
import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from evermatter import cloud_grant
from evermatter.cloud_binding_store import StorageBindingJournal
from evermatter.cloud_export_attempts import ExportAttempts
from evermatter.cloud_export_executor import ProtectedExports
from evermatter.cloud_export_protocol import (
    CA_FILE,
    CREDENTIAL_DIR,
    EXPORT_PATH,
    PACK_PHASE,
    PAUSE_PHASE,
    TOKEN_FILE,
    UPLOAD_PHASE,
    VERIFY_BLOCK_BYTES,
)
from evermatter.cloud_export_storage import ExportStorage, staging_client
from evermatter.cloud_storage_binding import StorageBindings
from evermatter.vault_portability import verify_export_stream
from starlette.applications import Starlette

from cellctl.exports import ExportRow, ExportSize
from cellctl.manifests import CellManifestSpec, render_export_job

from .conftest import CellDatabase, insert_tenant
from .test_executor_export_publication import Kubernetes
from .test_k3s_integration import MINIO_ACCESS_KEY, MINIO_IMAGE, MINIO_SECRET_KEY, _disposable_tls

IMAGE = os.environ.get("CELLCTL_K3S_IMPORT_IMAGE")
pytestmark = pytest.mark.skipif(
    not IMAGE or shutil.which("docker") is None,
    reason="set CELLCTL_K3S_IMPORT_IMAGE to the source-built Cloud image and run Docker",
)
BUCKET = "export-publication"
PART_BYTES = 5 * 1024 * 1024  # S3's smallest part that is not the last
# Random bytes do not compress, so these sizes fix the archive: one member above 8 MiB, and a ciphertext of more than
# three parts and three verification blocks.
MEMBER_SIZES = {"Evidence/large.bin": 9 << 20, "Evidence/medium.bin": 6 << 20, "Evidence/small.bin": 4 << 20,
                "Evidence/tiny.bin": 3 << 20}
CONTAINER_USER = "10001:10001"


def _run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(command, check=False, capture_output=True, text=True)
    # The failing command's own output names the cause; a bare exit status would not.
    assert not check or done.returncode == 0, f"{command[:8]} ended {done.returncode}: {done.stdout[-2000:]}{done.stderr[-4000:]}"
    return done


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class CountingTransport(httpx.AsyncBaseTransport):
    """The ciphertext bytes that the executor's relay reads from the bucket."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner, self.bytes = inner, 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._inner.handle_async_request(request)
        counter = self

        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                async for chunk in response.stream:  # type: ignore[union-attr]
                    counter.bytes += len(chunk)
                    yield chunk

            async def aclose(self) -> None:
                await response.stream.aclose()  # type: ignore[union-attr]

        return httpx.Response(response.status_code, headers=response.headers, stream=Stream(),
                              extensions=response.extensions)


@dataclass
class Scene:
    work: Path
    cell: str
    export_id: UUID
    kube: Kubernetes
    cell_dir: Path
    staging_dir: Path
    ca: Path
    recipient: str
    identity: Path
    grant: str
    signer_pem: str
    executor_url: str
    owner_dsn: str
    s3: Any
    relay: CountingTransport
    members: dict[str, bytes]


def _image_run(*arguments: str, stdin: bytes | None = None, entrypoint: str, mounts: tuple[Path, ...] = ()) -> bytes:
    command = ["docker", "run", "--rm", "--network=none", "--user", f"{os.getuid()}:{os.getgid()}", "-i",
               *(part for mount in mounts for part in ("--mount", f"type=bind,src={mount},dst=/fixture")),
               f"--entrypoint={entrypoint}", IMAGE, *arguments]
    return subprocess.run(command, input=stdin, check=True, capture_output=True).stdout


def _tls_files(work: Path) -> tuple[Path, Path, Path]:
    ca, leaf, key = _disposable_tls("127.0.0.1", name="Export publication proof")
    (work / "tls").mkdir()
    paths = (work / "tls" / "ca.pem", work / "tls" / "public.crt", work / "tls" / "private.key")
    for path, content in zip(paths, (ca, leaf, key), strict=True):
        path.write_bytes(content)
    return paths


@asynccontextmanager
async def _minio(work: Path, ca: Path, public: Path, private: Path) -> AsyncIterator[tuple[str, Any]]:
    port, name = _free_port(), f"export-publication-minio-{uuid4().hex[:8]}"
    certificates = work / "minio-certificates"
    certificates.mkdir()
    shutil.copy(public, certificates / "public.crt")
    shutil.copy(private, certificates / "private.key")
    (certificates / "private.key").chmod(0o644)
    _run(["docker", "run", "--detach", "--name", name, "--network=host", "--user", "0:0",
          "--mount", f"type=bind,src={certificates},dst=/certificates,readonly",
          "-e", f"MINIO_ROOT_USER={MINIO_ACCESS_KEY}", "-e", f"MINIO_ROOT_PASSWORD={MINIO_SECRET_KEY}",
          # Owner exports ask for encryption at rest (SSE-S3), which MinIO serves only with a KMS key.
          "-e", "MINIO_KMS_SECRET_KEY=export-proof:" + b64encode(os.urandom(32)).decode("ascii"),
          MINIO_IMAGE, "server", "/data", "--address", f"127.0.0.1:{port}", "--certs-dir", "/certificates"])
    endpoint = f"https://127.0.0.1:{port}"
    client = staging_client(endpoint, MINIO_ACCESS_KEY, MINIO_SECRET_KEY, verify=str(ca))
    try:
        for _ in range(60):
            try:
                client.create_bucket(Bucket=BUCKET)
                break
            except Exception:  # noqa: BLE001 -- the store is still starting
                await asyncio.sleep(1)
        else:
            raise AssertionError(_run(["docker", "logs", name], check=False).stdout)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        yield endpoint, client
    finally:
        _run(["docker", "rm", "--force", name], check=False)


def _vault(cell_dir: Path, cell: str) -> dict[str, bytes]:
    """The cell volume as the runtime leaves it, plus the members that fix the archive's size."""
    cell_dir.chmod(0o777)
    _run(["docker", "run", "--rm", "--network=none", "--user", CONTAINER_USER, "--read-only", "--tmpfs", "/tmp",
          "--mount", f"type=bind,src={cell_dir},dst=/data", "-e", "EXOMEM_CLOUD_CELL=1", "-e", f"EXOMEM_CLOUD_CELL_ID={cell}",
          IMAGE, "cell-init", "--vault", "/data/vault"])
    members = {path: os.urandom(size) for path, size in MEMBER_SIZES.items()}
    # cell-init leaves the vault's folders private to the cell's user, so the members go in as that user.
    source = cell_dir.parent / "members"
    for path, content in members.items():
        target = source / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        target.chmod(0o644)
    for folder in [source, *(path for path in source.rglob("*") if path.is_dir())]:
        folder.chmod(0o755)
    _run(["docker", "run", "--rm", "--network=none", "--user", CONTAINER_USER, "--read-only",
          "--mount", f"type=bind,src={source},dst=/members,readonly", "--mount", f"type=bind,src={cell_dir},dst=/data",
          "--entrypoint=python", IMAGE, "-c",
          "import os, shutil; shutil.copytree('/members', '/data/vault', dirs_exist_ok=True); os.chmod('/data/vault', 0o700)"])
    return members


def _docker_phase(job: dict, *, name: str, hosts: dict[str, Path], log: Path) -> list[str]:
    """What the kubelet does with a rendered Job: its volumes become bind mounts and tmpfs, its command and env run
    in the image under the Job's own security context."""
    pod = job["spec"]["template"]["spec"]
    container = pod["containers"][0]
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    arguments = ["docker", "run", "--rm", "--name", name, "--network=host", "--user", CONTAINER_USER, "--read-only",
                 "--cap-drop=ALL", "--security-opt=no-new-privileges", "--mount", f"type=bind,src={log},dst=/dev/termination-log"]
    for mount in container["volumeMounts"]:
        volume = volumes[mount["name"]]
        if "emptyDir" in volume:
            arguments += ["--tmpfs", f"{mount['mountPath']}:rw,mode=1777,size=64m"]
            continue
        host = hosts[volume.get("persistentVolumeClaim", {}).get("claimName") or mount["name"]]
        source = host / mount["subPath"] if "subPath" in mount else host
        arguments += ["--mount", f"type=bind,src={source},dst={mount['mountPath']}" + (",readonly" if mount.get("readOnly") else "")]
    # The bucket's certificate stands for the public CA that a provider's certificate chains to in production.
    arguments += ["-e", f"SSL_CERT_FILE={CREDENTIAL_DIR}/{CA_FILE}"]
    arguments += [part for variable in container["env"] if "value" in variable
                  for part in ("-e", f"{variable['name']}={variable['value']}")]
    command = container["command"]
    return [*arguments, f"--entrypoint={command[0]}", IMAGE, *command[1:]]


async def _start(arguments: list[str]) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(*arguments, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)


async def _finish(process: asyncio.subprocess.Process, log: Path, phase: str) -> None:
    _, stderr = await asyncio.wait_for(process.communicate(), timeout=600)
    assert process.returncode == 0, f"{phase} ended {process.returncode}: {log.read_text()} {stderr.decode(errors='replace')[-3000:]}"


@asynccontextmanager
async def _scene(cell_db: CellDatabase, tmp_path: Path) -> AsyncIterator[Scene]:
    work = tmp_path / "scene"
    work.mkdir()
    ca, public, private = _tls_files(work)
    cell, export_id, signer = b32encode(uuid4().bytes[:10]).decode().lower(), uuid4(), Ed25519PrivateKey.generate()
    key_file = work / "age-key.txt"
    _image_run("-o", "/fixture/age-key.txt", entrypoint="age-keygen", mounts=(work,))
    recipient = _image_run("-y", "/fixture/age-key.txt", entrypoint="age-keygen", mounts=(work,)).decode().strip()
    now = int(time.time())
    grant = jwt.encode({
        "aud": cloud_grant.GRANT_AUDIENCE, "iat": now, "exp": now + 3600, "jti": str(uuid4()), "tenant_id": str(uuid4()),
        "cell_id": cell, "operation": "export", "operation_id": str(export_id),
        "object_key": f"exports/{cell}/{export_id}.age", "recipient": recipient,
    }, signer, algorithm="EdDSA", headers={"typ": "JWT"})
    signer_pem = signer.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    owner_dsn = cell_db.dsn(role="substrate_owner")
    owner = await asyncpg.connect(owner_dsn)
    try:
        await owner.execute(
            "INSERT INTO exomem_cloud_cells(cell_id, tenant_id, desired_state, encrypted_exports_enrolled_at)"
            " VALUES($1, $2, 'stopped', now())", cell, await insert_tenant(owner, cell))
        await owner.execute(
            "INSERT INTO exomem_cloud_exports(export_id, cell_id, recipient, operation_grant) VALUES($1, $2, $3, $4)",
            export_id, cell, recipient, grant)
    finally:
        await owner.close()
    cell_dir, staging_dir = work / "cell", work / "staging"
    cell_dir.mkdir()
    staging_dir.mkdir()
    staging_dir.chmod(0o777)
    members = await asyncio.to_thread(_vault, cell_dir, cell)
    kube = Kubernetes(cell, export_id)
    async with _minio(work, ca, public, private) as (endpoint, s3), \
            asyncpg.create_pool(cell_db.dsn(role="exomem_executor"), min_size=1, max_size=6) as pool, kube.client() as api:
        await StorageBindings(StorageBindingJournal(pool), api, lambda _cell: (kube.namespace,)).bind(cell)
        port = _free_port()
        executor_url = f"https://127.0.0.1:{port}{EXPORT_PATH}"
        relay = CountingTransport(httpx.AsyncHTTPTransport(verify=ssl.create_default_context(cafile=str(ca))))
        routes = ProtectedExports(
            api=api, audience=executor_url, cell_namespaces=lambda _cell: (kube.namespace,),
            grant_env={cloud_grant.GRANT_PUBLIC_KEY_ENV: signer_pem, cloud_grant.GRANT_NEXT_PUBLIC_KEY_ENV: ""},
            store=ExportAttempts(pool),
            storage=ExportStorage(s3, BUCKET, key_id=MINIO_ACCESS_KEY, key_secret=MINIO_SECRET_KEY,  # type: ignore[arg-type]
                                  endpoint=endpoint),
            relay=httpx.AsyncClient(transport=relay), link_seconds=24 * 3600, observe=lambda *_: None,
        ).routes()
        server = uvicorn.Server(uvicorn.Config(
            Starlette(routes=routes), host="127.0.0.1", port=port, ssl_certfile=str(public), ssl_keyfile=str(private),
            log_level="warning"))
        serving = asyncio.create_task(server.serve())
        try:
            for _ in range(100):
                if server.started:
                    break
                await asyncio.sleep(0.1)
            assert server.started
            yield Scene(work, cell, export_id, kube, cell_dir, staging_dir, ca, recipient, key_file, grant, signer_pem,
                        executor_url, owner_dsn, s3, relay, members)
        finally:
            server.should_exit = True
            await serving
            # The phases' files belong to the container user, so the host user takes them back before cleanup.
            _run(["docker", "run", "--rm", "--user", "0:0", "--network=none", "--mount", f"type=bind,src={work},dst=/work",
                  "--entrypoint=chown", IMAGE, "-R", f"{os.getuid()}:{os.getgid()}", "/work"], check=False)


def _token(kube: Kubernetes, phase: str, uid: UUID) -> str:
    return jwt.encode({"exp": int(time.time()) + 600, "pod": str(uid), "name": kube.pod_name(phase, uid), "jti": str(uuid4())},
                      "fixture-only-token-accepted-by-fake-api", algorithm="HS256")


def _authority(scene: Scene, phase: str, uid: UUID) -> Path:
    """The projected credential of one Pod: its token and the CA that vouches for the executor."""
    directory = scene.work / f"authority-{phase}"
    directory.mkdir()
    (directory / TOKEN_FILE).write_text(_token(scene.kube, phase, uid))
    shutil.copy(scene.ca, directory / CA_FILE)
    for entry in directory.iterdir():
        entry.chmod(0o444)
    return directory


async def test_a_protected_export_publishes_only_the_sealed_and_verified_version(cell_db, tmp_path) -> None:
    """Defect: any break between the seal, the completion, the relayed readback, the publication and the client's
    version check, or a drift between cellctl's rendered Jobs and what the image and the executor accept, publishes
    an archive that the client cannot trust, or nothing at all."""
    async with _scene(cell_db, tmp_path) as scene:
        spec = CellManifestSpec(
            cell_id=scene.cell, image=IMAGE, replicas=0, read_only=False, enforce_pod_templates=True, local_volume=True,
            export_executor_url=scene.executor_url, protected_executor_namespace="exomem-protected",
            grant_public_key=scene.signer_pem)
        item = ExportRow(str(scene.export_id), scene.cell, "requested", datetime.now(UTC), recipient=scene.recipient,
                         operation_grant=scene.grant)
        size = ExportSize(max_bytes=1 << 30, part_bytes=PART_BYTES, parts=16)
        pause_uid, upload_uid, pack_uid = uuid4(), uuid4(), uuid4()
        scene.kube.run_pod(PAUSE_PHASE, pause_uid)
        scene.kube.run_pod(PACK_PHASE, pack_uid)
        claims = {"cell-data": scene.cell_dir, f"export-staging-{scene.export_id.hex}": scene.staging_dir}

        def phase(name: str, uid: UUID) -> tuple[list[str], Path]:
            log = scene.work / f"{name}.log"
            log.touch()
            log.chmod(0o666)
            job = render_export_job(spec, item, name, size=size, deadline_seconds=1800)
            hosts = {**claims, "export-authority": _authority(scene, name, uid)}
            return _docker_phase(job, name=f"export-publication-{name}-{uuid4().hex[:6]}", hosts=hosts, log=log), log

        arguments, log = phase(PAUSE_PHASE, pause_uid)
        await _finish(await _start(arguments), log, PAUSE_PHASE)
        # The upload and the pack run together: the pack seals while the upload sends what it has packed.
        (upload_arguments, upload_log), (pack_arguments, pack_log) = phase(UPLOAD_PHASE, upload_uid), phase(PACK_PHASE, pack_uid)
        upload, pack = await _start(upload_arguments), await _start(pack_arguments)
        await asyncio.gather(_finish(upload, upload_log, UPLOAD_PHASE), _finish(pack, pack_log, PACK_PHASE))

        owner = await asyncpg.connect(scene.owner_dsn)
        try:
            attempt = await owner.fetchrow("SELECT * FROM exomem_cloud_export_attempts WHERE export_id = $1", scene.export_id)
        finally:
            await owner.close()
        key = f"exports/{scene.cell}/{scene.export_id}.age"
        listed = scene.s3.list_object_versions(Bucket=BUCKET, Prefix=key).get("Versions", [])  # type: ignore[attr-defined]
        assert [entry["VersionId"] for entry in listed] == [attempt["version_id"]]
        assert attempt["verified_at"] is not None and attempt["ended_at"] is None
        assert attempt["sealed_parts"] >= 3 and attempt["sealed_bytes"] > 2 * VERIFY_BLOCK_BYTES
        assert listed[0]["Size"] == attempt["sealed_bytes"]
        link = urlsplit(attempt["link_url"])
        assert parse_qs(link.query)["versionId"] == [attempt["version_id"]]
        # The pack read the sealed version back once through the executor, never more than twice over.
        assert attempt["sealed_bytes"] <= scene.relay.bytes <= 2 * attempt["sealed_bytes"] + 4 * VERIFY_BLOCK_BYTES

        # A write under the key that the executor did not make, as a leaked storage credential allows: it adds a
        # newer version, and the link still serves the version that the executor verified.
        scene.s3.put_object(Bucket=BUCKET, Key=key, Body=b"leaked")  # type: ignore[attr-defined]
        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=str(scene.ca))) as client:
            ciphertext = (await client.get(attempt["link_url"])).content
        assert len(ciphertext) == attempt["sealed_bytes"]
        assert hashlib.sha256(ciphertext).hexdigest() == attempt["sealed_sha256"]
        archive = await asyncio.to_thread(
            _image_run, "--decrypt", "-i", "/fixture/age-key.txt", stdin=ciphertext, entrypoint="age", mounts=(scene.work,))
        verified = verify_export_stream(io.BytesIO(archive), len(archive), expected_cell_id=scene.cell,
                                        expected_operation_id=str(scene.export_id))
        assert verified is not None
        with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
            assert {path: zipped.read(path) for path in scene.members if path in zipped.namelist()} == scene.members
