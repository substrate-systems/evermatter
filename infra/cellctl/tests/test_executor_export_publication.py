"""The protected executor's export steps over the real Substrate schema and the executor's own database role.

Kubernetes is a mock transport holding recorded documents of one cell: its namespace, its data claim, the export's
staging claim, the phase Pods and the TokenReview that names whichever Pod holds a token. PostgreSQL is real, with
Substrate's migrations and grants, so these tests prove what the schema's guards and the executor's grants leave to
the executor's SQL. The staging bucket's control calls go to an in-memory double because botocore does not run over
httpx's mock transport; the ranged reads go through a recording mock transport. A real bucket is proven by
`tests/test_executor_export_storage.py` and by `test_protected_export_publication.py`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from base64 import b32encode
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from evermatter import cloud_grant
from evermatter.cloud_binding_store import StorageBindingJournal
from evermatter.cloud_export_attempts import AttemptRefused, ExportAttempts
from evermatter.cloud_export_executor import ProtectedExports
from evermatter.cloud_export_protocol import (
    ADMIT,
    CAPTURE,
    EXPORT_PATH,
    PACK_PHASE,
    PART,
    PAUSE_PHASE,
    PHASE_STEPS,
    PRESIGN_MAX_SECONDS,
    RANGE,
    SEAL,
    VERIFIED,
    WORKER_SERVICE_ACCOUNT,
    pod_name_prefix,
)
from evermatter.cloud_export_storage import StorageUnavailable, UploadedPart
from evermatter.cloud_export_sweeper import ExportSweeper
from evermatter.cloud_storage_binding import StorageBindings
from starlette.applications import Starlette

from .conftest import CellDatabase, insert_tenant

EXECUTOR = "https://executor.example.test"
HETZNER = "csi.hetzner.cloud"
RECIPIENT = "age1signedtestrecipient"
SEAL_BYTES = 12 * 1024 * 1024
DIGEST = "ab" * 32
_CONTAINER = {PAUSE_PHASE: "export-pause", PACK_PHASE: "export-pack"}


class Kubernetes:
    """The recorded objects of one cell and export, and the TokenReview that authenticates whichever Pod a token names."""

    def __init__(self, cell: str, export_id: UUID) -> None:
        self.cell, self.export_id, self.namespace = cell, export_id, f"exo-cell-{cell}"
        self.new_namespace = f"evm-cell-{cell}"
        self.namespaces = (self.namespace, self.new_namespace)
        self.staging_claim = f"export-staging-{export_id.hex}"
        # A test gate that holds a TokenReview open, and the count of reviews that are answering right now.
        self.review_gate: asyncio.Event | None = None
        self.reviews_in_flight = 0
        self.documents: dict[str, dict] = {
            f"/api/v1/namespaces/{self.namespace}": {
                "metadata": {"uid": str(uuid4()), "labels": {"exomem.io/cloud-cell": cell}},
            },
        }
        # The journal binds a provider volume to one cell only, so each volume gets a handle of its own.
        self.add_volume(claim="cell-data", volume="volume-data")
        self.add_volume(claim=self.staging_claim, volume="volume-staging")

    def add_twin_namespace(self) -> None:
        """The cell's other name exists too; its labels do not matter to the stop."""
        self.documents[f"/api/v1/namespaces/{self.new_namespace}"] = {"metadata": {"uid": str(uuid4()), "labels": {}}}

    def add_volume(self, *, claim: str, volume: str) -> None:
        claim_uid = uuid4()
        self.documents[f"/api/v1/namespaces/{self.namespace}/persistentvolumeclaims/{claim}"] = {
            "metadata": {"uid": str(claim_uid)}, "spec": {"volumeName": volume}, "status": {"phase": "Bound"},
        }
        self.documents[f"/api/v1/persistentvolumes/{volume}"] = {
            "metadata": {"uid": str(uuid4())},
            "spec": {
                "claimRef": {"namespace": self.namespace, "name": claim, "uid": str(claim_uid)},
                "csi": {"driver": HETZNER, "volumeHandle": str(uuid4().int % 10**9 + 1)},
            },
        }

    def pod_name(self, phase: str, uid: UUID) -> str:
        return pod_name_prefix(str(self.export_id), phase) + uid.hex[:5]

    def run_pod(self, phase: str, uid: UUID, *, data_claim: str | None = None) -> None:
        """Kubernetes now holds this phase Pod, running, with the claims that cellctl's template mounts."""
        container, staging = _CONTAINER[phase], self.staging_claim
        mounts = {PAUSE_PHASE: {"/data": data_claim or "cell-data", "/staging": staging},
                  PACK_PHASE: {"/data": data_claim or staging}}[phase]
        self.documents[f"/api/v1/namespaces/{self.namespace}/pods/{self.pod_name(phase, uid)}"] = {
            "metadata": {"uid": str(uid)},
            "spec": {
                "containers": [{"name": container, "volumeMounts": [
                    {"name": f"volume-{index}", "mountPath": path} for index, path in enumerate(mounts)]}],
                "volumes": [{"name": f"volume-{index}", "persistentVolumeClaim": {"claimName": claim}}
                            for index, claim in enumerate(mounts.values())],
            },
            "status": {"phase": "Running", "podIP": "10.42.0.9", "containerStatuses": [
                {"name": container, "started": True, "state": {"running": {"startedAt": "2026-12-04T08:00:00Z"}}}]},
        }

    def client(self) -> httpx.AsyncClient:
        async def answer(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return await self._token_review(request)
            document = self.documents.get(request.url.path)
            return httpx.Response(200, json=document) if document is not None else httpx.Response(404, json={})

        return httpx.AsyncClient(base_url="https://kubernetes.example.test", transport=httpx.MockTransport(answer))

    async def _token_review(self, request: httpx.Request) -> httpx.Response:
        self.reviews_in_flight += 1
        try:
            if self.review_gate is not None:
                await self.review_gate.wait()
            spec = json.loads(request.content)["spec"]
            try:
                claims = jwt.decode(spec["token"], options={"verify_signature": False})
                pod_name, pod_uid = claims["name"], claims["pod"]
            except (jwt.DecodeError, KeyError, TypeError):
                # A token that no service account of this cluster owns answers unauthenticated, as the API would.
                return httpx.Response(201, json={"status": {"authenticated": False, "audiences": spec["audiences"]}})
            return httpx.Response(201, json={"status": {
                "authenticated": True, "audiences": spec["audiences"],
                "user": {
                    "username": f"system:serviceaccount:{self.namespace}:{WORKER_SERVICE_ACCOUNT}", "uid": str(uuid4()),
                    "extra": {"authentication.kubernetes.io/pod-name": [pod_name],
                              "authentication.kubernetes.io/pod-uid": [pod_uid]},
                },
            }})
        finally:
            self.reviews_in_flight -= 1


@dataclass
class Bucket:
    """The staging bucket's control calls, in memory and recorded; the double has the methods the routes use."""

    bucket_url: httpx.URL = httpx.URL("https://staging.example.test/export-bucket")
    calls: list[str] = field(default_factory=list)
    uploaded: list[tuple[int, int]] = field(default_factory=list)
    versions: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    purged: list[str] = field(default_factory=list)

    async def create(self, cell_id: str, export_id: str) -> str:
        self.calls.append("create")
        return "upload-1"

    def presign_part(self, cell_id: str, export_id: str, upload_id: str, part: int, *, expires_in: int) -> str:
        return f"{self.bucket_url}/exports/{cell_id}/{export_id}.age?partNumber={part}&uploadId={upload_id}"

    async def list_parts(self, cell_id: str, export_id: str, upload_id: str) -> list[UploadedPart]:
        return [UploadedPart(number, size, f'"etag-{number}"') for number, size in self.uploaded]

    async def complete(self, cell_id: str, export_id: str, upload_id: str, parts) -> str:
        self.calls.append("complete")
        self.versions.append("version-1")
        return self.versions[-1]

    async def head(self, cell_id: str, export_id: str, version: str) -> int:
        return SEAL_BYTES

    def presign_get(self, cell_id: str, export_id: str, version: str, *, expires_in: int) -> str:
        return f"{self.bucket_url}/exports/{cell_id}/{export_id}.age?versionId={version}&X-Amz-Expires={expires_in}"

    def sign_read(self, url: str, requested_range: str) -> httpx.Headers:
        return httpx.Headers({"Authorization": "AWS4-HMAC-SHA256 fixture-only"})

    async def remove_key(self, cell_id: str, export_id: str) -> None:
        self.removed.append(export_id)

    async def purge_prefix(self, cell_id: str) -> bool:
        self.purged.append(cell_id)
        return True


@dataclass
class World:
    """One enrolled cell with a bound volume and a requested protected export, and the executor's routes over it."""

    cell: str
    export_id: UUID
    binding_id: UUID
    kube: Kubernetes
    pool: asyncpg.Pool
    owner_dsn: str
    cellctl_dsn: str
    storage: Bucket
    relayed: list[httpx.Request]
    attempts: ExportAttempts
    app: Starlette

    def worker_token(self, step: str, pod: UUID) -> str:
        """The token a phase Pod's authority volume projects, for a call or to be reused across calls."""
        phase = next(phase for phase, steps in PHASE_STEPS.items() if step in steps)
        return jwt.encode(
            {"exp": int(time.time()) + 600, "pod": str(pod), "name": self.kube.pod_name(phase, pod), "jti": str(uuid4())},
            "fixture-only-token-accepted-by-fake-api", algorithm="HS256",
        )

    async def call(self, step: str, pod: UUID, fields: dict | None = None, *, token: str | None = None,
                   address: str = "192.0.2.1") -> httpx.Response:
        """What a phase Pod sends: its token and the step's fields; a forged token still reaches the TokenReview."""
        token = token or self.worker_token(step, pod)
        transport = httpx.ASGITransport(app=self.app, client=(address, 12345))
        async with httpx.AsyncClient(transport=transport, base_url=EXECUTOR) as http:
            return await http.post(f"{EXPORT_PATH}/{step}", json={"export_id": str(self.export_id), **(fields or {})},
                                   headers={"Authorization": f"Bearer {token}"})

    async def owner(self, statement: str, *arguments: object) -> list[asyncpg.Record]:
        connection = await asyncpg.connect(self.owner_dsn)
        try:
            return await connection.fetch(statement, *arguments)
        finally:
            await connection.close()

    async def attempt(self) -> asyncpg.Record | None:
        rows = await self.owner("SELECT * FROM exomem_cloud_export_attempts WHERE export_id = $1", self.export_id)
        return rows[0] if rows else None

    async def sweep(self) -> None:
        await ExportSweeper(self.attempts, self.storage).run_once()  # type: ignore[arg-type]

    async def sealed(self, pack: UUID | None = None) -> UUID:
        """Drive the export through pause, upload and the pack's seal; return the pack Pod that sealed it."""
        pause, upload, pack = uuid4(), uuid4(), pack or uuid4()
        self.kube.run_pod(PAUSE_PHASE, pause)
        assert (await self.call(ADMIT, pause)).status_code == 200
        assert (await self.call(CAPTURE, pause)).status_code == 200
        assert (await self.call(PART, upload, {"part": 1})).status_code == 200
        self.storage.uploaded = [(1, 8 * 1024 * 1024), (2, SEAL_BYTES - 8 * 1024 * 1024)]
        self.kube.run_pod(PACK_PHASE, pack)
        assert (await self.call(SEAL, pack, SEAL_FIELDS)).status_code == 200
        return pack


SEAL_FIELDS = {"bytes": SEAL_BYTES, "sha256": DIGEST, "parts": 2}


def _pem(key: Ed25519PrivateKey) -> str:
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


@asynccontextmanager
async def _world(cell_db: CellDatabase, *, link_seconds: int = 24 * 3600, grant_seconds: int = 3600) -> AsyncIterator[World]:
    cell = b32encode(uuid4().bytes[:10]).decode().lower()
    export_id, signer = uuid4(), Ed25519PrivateKey.generate()
    kube = Kubernetes(cell, export_id)
    now = int(time.time())
    grant = jwt.encode({
        "aud": cloud_grant.GRANT_AUDIENCE, "iat": now, "exp": now + grant_seconds, "jti": str(uuid4()),
        "tenant_id": str(uuid4()), "cell_id": cell, "operation": "export", "operation_id": str(export_id),
        "object_key": f"exports/{cell}/{export_id}.age", "recipient": RECIPIENT,
    }, signer, algorithm="EdDSA", headers={"typ": "JWT"})
    owner_dsn = cell_db.dsn(role="substrate_owner")
    owner = await asyncpg.connect(owner_dsn)
    try:
        await owner.execute(
            "INSERT INTO exomem_cloud_cells(cell_id, tenant_id, desired_state, encrypted_exports_enrolled_at)"
            " VALUES($1, $2, 'stopped', now())", cell, await insert_tenant(owner, cell),
        )
        await owner.execute(
            "INSERT INTO exomem_cloud_exports(export_id, cell_id, recipient, operation_grant) VALUES($1, $2, $3, $4)",
            export_id, cell, RECIPIENT, grant,
        )
    finally:
        await owner.close()
    async with asyncpg.create_pool(cell_db.dsn(role="exomem_executor"), min_size=1, max_size=6) as pool, \
            kube.client() as api:
        binding = await StorageBindings(StorageBindingJournal(pool), api, lambda _cell: kube.namespaces).bind(cell)
        storage, relayed = Bucket(), []

        def record(request: httpx.Request) -> httpx.Response:
            """A bucket that holds the sealed version: it answers a ranged read of it with the right headers."""
            relayed.append(request)
            first, last = (int(bound) for bound in request.headers["Range"].removeprefix("bytes=").split("-"))

            async def body() -> AsyncIterator[bytes]:
                # A streamed body: the relay reads it with `aiter_raw`, which a pre-read mock body refuses.
                yield b"\x07" * (last - first + 1)

            return httpx.Response(206, content=body(), headers={
                "X-Amz-Version-Id": "version-1", "Content-Range": f"bytes {first}-{last}/{SEAL_BYTES}",
                "Content-Length": str(last - first + 1),
            })

        attempts = ExportAttempts(pool)
        routes = ProtectedExports(
            api=api, audience=EXECUTOR + EXPORT_PATH, cell_namespaces=lambda _cell: kube.namespaces,
            grant_env={cloud_grant.GRANT_PUBLIC_KEY_ENV: _pem(signer), cloud_grant.GRANT_NEXT_PUBLIC_KEY_ENV: ""},
            store=attempts, storage=storage,  # type: ignore[arg-type]
            relay=httpx.AsyncClient(transport=httpx.MockTransport(record)), link_seconds=link_seconds,
            observe=lambda *_: None,
        ).routes()
        yield World(cell, export_id, binding.storage_binding_id, kube, pool, owner_dsn, cell_db.dsn(role="exomem_cellctl"),
                    storage, relayed, attempts, Starlette(routes=routes))


async def test_a_pause_on_another_volume_is_refused_and_opens_no_attempt(cell_db, caplog) -> None:
    async with _world(cell_db) as world:
        world.kube.add_volume(claim="foreign-data", volume="volume-foreign")
        pause = uuid4()
        world.kube.run_pod(PAUSE_PHASE, pause, data_claim="foreign-data")

        with caplog.at_level(logging.WARNING, logger="evermatter.cloud_export_executor"):
            refused = await world.call(ADMIT, pause)

        assert refused.status_code == 403 and refused.json() == {"code": "EXPORT_EXECUTOR_STORAGE_REFUSED"}
        # The client learns no reason; the log names the check that refused.
        assert "refused by storage: the volume under the pause's data mount is not the one its binding names" in caplog.text
        assert await world.attempt() is None


async def test_a_twin_namespace_refuses_export_admission(cell_db) -> None:
    async with _world(cell_db) as world:
        pause = uuid4()
        world.kube.run_pod(PAUSE_PHASE, pause)
        world.kube.add_twin_namespace()

        refused = await world.call(ADMIT, pause)

        assert refused.status_code == 403 and refused.json() == {"code": "EXPORT_EXECUTOR_STORAGE_REFUSED"}
        assert await world.attempt() is None


async def test_a_recreated_staging_claim_ends_the_attempt_before_any_completion(cell_db) -> None:
    async with _world(cell_db) as world:
        pause, upload, pack = uuid4(), uuid4(), uuid4()
        world.kube.run_pod(PAUSE_PHASE, pause)
        assert (await world.call(ADMIT, pause)).status_code == 200
        assert (await world.call(CAPTURE, pause)).status_code == 200
        assert (await world.call(PART, upload, {"part": 1})).status_code == 200
        # Another claim under the staging claim's name, before the pack mounts it.
        world.kube.add_volume(claim=world.kube.staging_claim, volume="volume-recreated")
        world.kube.run_pod(PACK_PHASE, pack)
        world.storage.uploaded = [(1, 8 * 1024 * 1024), (2, SEAL_BYTES - 8 * 1024 * 1024)]

        refused = await world.call(SEAL, pack, SEAL_FIELDS)

        assert refused.status_code == 403 and refused.json() == {"code": "EXPORT_EXECUTOR_STORAGE_REFUSED"}
        assert (await world.attempt())["ended_at"] is not None
        assert "complete" not in world.storage.calls


async def test_an_export_superseded_after_the_seal_is_not_published(cell_db) -> None:
    async with _world(cell_db) as world:
        pack = await world.sealed()
        await world.owner("UPDATE exomem_cloud_exports SET requested_state = 'superseded' WHERE export_id = $1", world.export_id)

        refused = await world.call(VERIFIED, pack, {"version": "version-1"})

        assert refused.status_code == 409 and refused.json() == {"code": "EXPORT_ATTEMPT_ENDED"}
        assert (await world.attempt())["verified_at"] is None
        await world.sweep()
        assert (await world.attempt())["ended_at"] is not None and world.storage.removed == [str(world.export_id)]


async def test_a_source_binding_replaced_after_capture_is_not_published(cell_db) -> None:
    async with _world(cell_db) as world:
        pack = await world.sealed()
        world.kube.add_volume(claim="replacement-data", volume="volume-replacement")
        journal = StorageBindingJournal(world.pool)
        current = await journal.current(world.cell)
        async with world.kube.client() as api:
            replacement = await StorageBindings(
                journal, api, lambda _cell: (world.kube.namespace,), claim_name="replacement-data",
            )._volume(world.cell)
        assert await journal.replace(current, uuid4(), replacement) is not None

        # Only Substrate's guard knows the binding moved: the route has no check of its own to skip.
        refused = await world.call(VERIFIED, pack, {"version": "version-1"})

        assert refused.status_code == 409 and refused.json() == {"code": "EXPORT_ATTEMPT_ENDED"}
        row = await world.attempt()
        assert row["verified_at"] is None and row["link_url"] is None and row["ended_at"] is not None


async def test_a_twin_namespace_refuses_export_publication(cell_db) -> None:
    async with _world(cell_db) as world:
        pack = await world.sealed()
        world.kube.add_twin_namespace()

        refused = await world.call(VERIFIED, pack, {"version": "version-1"})

        assert refused.status_code == 403 and refused.json() == {"code": "EXPORT_EXECUTOR_STORAGE_REFUSED"}
        row = await world.attempt()
        assert row["verified_at"] is None and row["link_url"] is None


async def test_a_second_pack_pod_cannot_take_over_the_seal(cell_db) -> None:
    async with _world(cell_db) as world:
        first, second = await world.sealed(), uuid4()
        world.kube.run_pod(PACK_PHASE, second)

        refused = await world.call(SEAL, second, SEAL_FIELDS)

        assert refused.status_code == 403 and refused.json() == {"code": "EXPORT_EXECUTOR_POD_REFUSED"}
        assert (await world.attempt())["pack_pod_uid"] == first


async def test_a_published_version_survives_the_controllers_failure_and_goes_when_its_link_runs_out(cell_db) -> None:
    async with _world(cell_db, link_seconds=2) as world:
        pack = await world.sealed()

        published = await world.call(VERIFIED, pack, {"version": "version-1"})
        row = await world.attempt()
        assert published.status_code == 200 and row["verified_at"] is not None
        assert row["version_id"] == "version-1" and "versionId=version-1" in row["link_url"]

        # cellctl observes a failure after publication: the version stays, and a repeated `verified` is a no-op.
        connection = await asyncpg.connect(world.cellctl_dsn)
        try:
            await connection.execute(
                "UPDATE exomem_cloud_exports SET observed_state = 'failed', error_code = 'export_failed' WHERE export_id = $1",
                world.export_id,
            )
        finally:
            await connection.close()
        await world.sweep()
        assert (await world.attempt())["ended_at"] is None and world.storage.removed == []
        assert (await world.call(VERIFIED, pack, {"version": "version-1"})).status_code == 200

        # The link runs out: the sweeper ends the attempt and removes the version, which kills the link.
        await asyncio.sleep(2.2)
        await world.sweep()
        assert (await world.attempt())["remote_removed_at"] is not None and world.storage.removed == [str(world.export_id)]


async def test_the_pack_reads_the_sealed_version_through_the_executor_with_the_buckets_credentials(cell_db) -> None:
    async with _world(cell_db) as world:
        pack = await world.sealed()

        read = await world.call(RANGE, pack, {"offset": 100, "length": 50})

        assert read.status_code == 200 and read.content == b"\x07" * 50
        assert (read.headers["X-Export-Version"], read.headers["X-Export-Offset"], read.headers["X-Export-Total"]) == (
            "version-1", "100", str(SEAL_BYTES),
        )
        [request] = world.relayed
        # The Pod's own token never reaches the bucket, and the read names the sealed version.
        assert request.headers["Authorization"] == "AWS4-HMAC-SHA256 fixture-only"
        assert request.url.params["versionId"] == "version-1"


async def test_a_range_outside_the_sealed_version_or_after_the_end_asks_the_provider_nothing(cell_db) -> None:
    async with _world(cell_db) as world:
        pack = await world.sealed()

        outside = await world.call(RANGE, pack, {"offset": SEAL_BYTES - 10, "length": 11})
        await world.owner("UPDATE exomem_cloud_export_attempts SET ended_at = clock_timestamp() WHERE export_id = $1",
                          world.export_id)
        after_end = await world.call(RANGE, pack, {"offset": 0, "length": 10})

        assert outside.status_code == 403 and after_end.status_code == 409
        assert world.relayed == []


async def test_a_completed_upload_publishes_nothing_until_the_pack_reports_its_readback(cell_db) -> None:
    async with _world(cell_db) as world:
        # The part URL accepted other bytes of the right size: the listing matches, so the upload completes.
        await world.sealed()

        row = await world.attempt()

        assert row["version_id"] == "version-1" and row["verified_at"] is None and row["link_url"] is None
        assert world.storage.calls.count("complete") == 1


async def test_a_deleted_cell_has_its_export_objects_purged_and_stamped(cell_db) -> None:
    async with _world(cell_db) as world:
        await world.sealed()
        await world.owner("UPDATE exomem_cloud_cells SET desired_state = 'deleted' WHERE cell_id = $1", world.cell)

        await world.sweep()
        await world.sweep()

        row = (await world.owner("SELECT protected_exports_purged_at FROM exomem_cloud_cells WHERE cell_id = $1", world.cell))[0]
        assert row["protected_exports_purged_at"] is not None and world.storage.purged == [world.cell]
        assert (await world.attempt())["remote_removed_at"] is not None
        assert str(uuid.UUID(str(world.export_id))) in world.storage.removed


async def test_no_phase_begins_after_the_grant_window_but_a_repeat_and_the_end_still_land(cell_db) -> None:
    async with _world(cell_db, grant_seconds=3) as world:
        pause, upload = uuid4(), uuid4()
        world.kube.run_pod(PAUSE_PHASE, pause)
        assert (await world.call(ADMIT, pause)).status_code == 200
        assert (await world.call(CAPTURE, pause)).status_code == 200
        await asyncio.sleep(3.3)

        late_part = await world.call(PART, upload, {"part": 1})
        # The route's own read already refuses; the guard refuses the same write for a caller that raced it.
        with pytest.raises(AttemptRefused):
            await world.attempts.bind_upload(world.export_id, upload)

        assert late_part.status_code == 409 and late_part.json() == {"code": "EXPORT_ATTEMPT_ENDED"}
        assert (await world.attempt())["upload_pod_uid"] is None
        # A repeat of a recorded phase writes nothing new, and the executor must still be able to end and clean up.
        assert await world.attempts.record_capture(world.export_id, pause) is not None
        assert await world.attempts.end(world.export_id)


async def test_late_evidence_of_a_store_action_lands_but_a_new_phase_and_publication_do_not(cell_db) -> None:
    """The pinned guard (Substrate 8ae6ec3e): evidence columns stay recordable until the attempt ends.

    The upload id and the seal's record of an action the provider already took are exempt from the authority
    window; binding a phase Pod after it is not, and publication never lands after it.
    """
    async with _world(cell_db, grant_seconds=3) as world, _world(cell_db, grant_seconds=3) as other:
        pause, upload, pack = uuid4(), uuid4(), uuid4()
        world.kube.run_pod(PAUSE_PHASE, pause)
        assert (await world.call(ADMIT, pause)).status_code == 200
        assert (await world.call(CAPTURE, pause)).status_code == 200
        assert await world.attempts.bind_upload(world.export_id, upload) is not None

        # The second cell's export records every phase inside the window, so its publication is a late write.
        pause2, upload2, pack2 = uuid4(), uuid4(), uuid4()
        other.kube.run_pod(PAUSE_PHASE, pause2)
        assert (await other.call(ADMIT, pause2)).status_code == 200
        assert (await other.call(CAPTURE, pause2)).status_code == 200
        assert await other.attempts.bind_upload(other.export_id, upload2) is not None
        assert await other.attempts.record_upload(other.export_id, upload2, "upload-2") is not None
        assert await other.attempts.record_seal(
            other.export_id, pack2, sealed_bytes=SEAL_BYTES, sealed_sha256=DIGEST, sealed_parts=2) is not None
        assert await other.attempts.record_version(other.export_id, pack2, "version-2") is not None

        await asyncio.sleep(3.3)

        # The upload's provider identity is evidence: it records after the window, until the attempt ends.
        assert await world.attempts.record_upload(world.export_id, upload, "upload-1") is not None
        # A pack Pod binding is a phase start: still refused after the window.
        with pytest.raises(AttemptRefused):
            await world.attempts.record_seal(
                world.export_id, pack, sealed_bytes=SEAL_BYTES, sealed_sha256=DIGEST, sealed_parts=2)
        with pytest.raises(AttemptRefused):
            await other.attempts.publish(
                other.export_id, pack2, "version-2",
                link_url="https://staging.example.test/e", link_expires_at=datetime.now(UTC) + timedelta(hours=1))
        assert await world.attempts.end(world.export_id)
        assert await other.attempts.end(other.export_id)


async def test_an_executor_clock_ahead_of_the_database_cannot_push_the_link_past_the_presign_maximum(
        cell_db, monkeypatch) -> None:
    # The route stamps the link's expiry from its own clock; Substrate refuses a link beyond seven days of `verified_at`.
    monkeypatch.setattr(ProtectedExports, "_now", staticmethod(lambda: datetime.now(UTC) + timedelta(minutes=5)))
    async with _world(cell_db, link_seconds=PRESIGN_MAX_SECONDS) as world:
        pack = await world.sealed()

        published = await world.call(VERIFIED, pack, {"version": "version-1"})

        row = await world.attempt()
        assert published.status_code == 200
        assert row["link_expires_at"] - row["verified_at"] == timedelta(seconds=PRESIGN_MAX_SECONDS)


async def test_a_forged_token_holds_no_lane_slot(cell_db) -> None:
    """Defect: a forged token sat on a lane slot for its TokenReview's span, so a couple of forged calls could
    hold every range slot and the export's own pack heard 'busy'."""
    async with _world(cell_db) as world:
        pack = await world.sealed()
        world.kube.review_gate = asyncio.Event()
        # A real attacker is another Pod: each forged call is its own address, so all three reach their reviews.
        forged = [
            asyncio.create_task(world.call(RANGE, uuid4(), {"offset": 0, "length": 1},
                                           token="forged", address=f"198.51.100.{7 + index}"))
            for index in range(3)
        ]
        await _until(lambda: world.kube.reviews_in_flight == len(forged) or all(call.done() for call in forged))
        world.kube.review_gate.set()
        replies = await asyncio.gather(*forged)

        assert world.kube.reviews_in_flight == 0
        assert [reply.status_code for reply in replies] == [401] * len(forged)
        assert (await world.call(RANGE, pack, {"offset": 0, "length": 1})).status_code == 200


async def _until(condition: Callable[[], bool], seconds: float = 5) -> None:
    """Poll a condition until it holds or a bounded wait runs out."""
    deadline = asyncio.get_running_loop().time() + seconds
    while not condition() and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.01)


async def test_one_addresss_forged_calls_past_its_per_client_cap_answer_busy(cell_db) -> None:
    """Defect: nothing bounded one client address's reviews in flight, so a burst of forged tokens from one Pod
    could hold every listener slot; the cap must be the address's own, and other Pods must still be served."""
    async with _world(cell_db) as world:
        pack = await world.sealed()
        # One reviewed pack token: its later call needs no second review, so a held gate cannot stall it.
        pack_token = world.worker_token(RANGE, pack)
        assert (await world.call(RANGE, pack, {"offset": 0, "length": 1}, token=pack_token)).status_code == 200
        world.kube.review_gate = asyncio.Event()
        # The range lane admits two calls from one peer: two forged calls hold that address's slots and their
        # reviews, and a third from the same address hears 'busy' while the reviews still wait.
        attacker = "198.51.100.23"
        held = [asyncio.create_task(world.call(RANGE, uuid4(), {"offset": 0, "length": 1},
                                             token="forged", address=attacker))
                for _ in range(2)]
        await _until(lambda: world.kube.reviews_in_flight == len(held))

        refused = await world.call(RANGE, uuid4(), {"offset": 0, "length": 1}, token="forged", address=attacker)
        assert refused.status_code == 429
        assert (await world.call(RANGE, pack, {"offset": 0, "length": 1}, token=pack_token)).status_code == 200

        world.kube.review_gate.set()
        replies = await asyncio.gather(*held)
        assert [reply.status_code for reply in replies] == [401] * len(held)


async def test_a_repeated_part_read_does_not_rewrite_the_attempt_row(cell_db) -> None:
    async with _world(cell_db) as world:
        pause, upload = uuid4(), uuid4()
        world.kube.run_pod(PAUSE_PHASE, pause)
        assert (await world.call(ADMIT, pause)).status_code == 200
        assert (await world.call(CAPTURE, pause)).status_code == 200
        assert (await world.call(PART, upload, {"part": 1})).status_code == 200
        before = (await world.owner(
            "SELECT xmin FROM exomem_cloud_export_attempts WHERE export_id = $1", world.export_id,
        ))[0]["xmin"]

        repeated = await world.call(PART, upload, {"part": 2})

        after = (await world.owner(
            "SELECT xmin FROM exomem_cloud_export_attempts WHERE export_id = $1", world.export_id,
        ))[0]["xmin"]
        assert repeated.status_code == 200
        assert after == before, "a repeat must not leave a dead tuple behind"


async def test_a_removal_that_keeps_failing_backs_off_instead_of_holding_back_newer_removals() -> None:
    exports = [(uuid4(), "cell") for _ in range(21)]
    newest = str(exports[-1][0])
    failing = {export_id for export_id, _ in exports[:-1]}

    class Attempts:
        async def end_unpublished_due(self) -> int:
            return 0

        async def end_published_due(self) -> int:
            return 0

        async def unremoved(self, excluding=()):
            excluded = set(excluding)
            return [pair for pair in exports if pair[0] not in excluded][:20]

        async def mark_removed(self, export_ids) -> None:
            for export_id in export_ids:
                exports.remove(next(pair for pair in exports if pair[0] == export_id))

        async def unpurged_cells(self):
            return []

        async def mark_purged(self, cell_ids) -> None:
            pass

        async def overdue(self, grace_seconds):
            return 0, 0

    class Storage:
        def __init__(self) -> None:
            self.removed = []

        async def remove_key(self, cell_id, export_id) -> None:
            if uuid.UUID(export_id) in failing:
                raise StorageUnavailable("fixture storage unavailable")
            self.removed.append(export_id)

        async def purge_prefix(self, cell_id) -> bool:
            return True

    storage = Storage()
    sweeper = ExportSweeper(Attempts(), storage, period=1.0)  # type: ignore[arg-type]

    first = await sweeper.run_once()
    second = await sweeper.run_once()

    assert first.removed == 0
    assert second.removed == 1 and storage.removed == [newest]
