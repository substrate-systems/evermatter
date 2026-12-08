"""The executor's serving registration over the real Substrate schema and the executor's own database role.

Kubernetes is a mock transport holding recorded documents of one cell: its namespace, claim, volume and serving Pod,
and the TokenReview that names whichever Pod holds a token. PostgreSQL is real, with Substrate's migrations and grants,
so these tests prove what the schema's guards and the executor's grants leave to the executor's SQL.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import time
from base64 import b32encode
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID, uuid4

import asyncpg
import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from evermatter.cloud_binding_store import StorageBindingJournal
from evermatter.cloud_import_registration import (
    REGISTRATION_PATH,
    SERVING_SERVICE_ACCOUNT,
    protected_import_registration_route,
    registration_request,
)
from evermatter.cloud_serving_registration import ServingRegistrations
from evermatter.cloud_storage_binding import StorageBindings
from starlette.applications import Starlette

from .conftest import CellDatabase, insert_tenant

EXECUTOR = "https://executor.example.test"
AUDIENCE = EXECUTOR + REGISTRATION_PATH
HETZNER = "csi.hetzner.cloud"


class Kubernetes:
    """The recorded objects of one cell, and the TokenReview that authenticates whichever Pod a token names."""

    def __init__(self, cell: str) -> None:
        self.cell, self.namespace = cell, f"exo-cell-{cell}"
        self.new_namespace = f"evm-cell-{cell}"
        self.namespaces = (self.namespace, self.new_namespace)
        self.pod_path = f"/api/v1/namespaces/{self.namespace}/pods/cell-0"
        self.documents: dict[str, dict] = {
            f"/api/v1/namespaces/{self.namespace}": {
                "metadata": {"uid": str(uuid4()), "labels": {"exomem.io/cloud-cell": cell}},
            },
        }
        # The journal binds a provider volume to one cell only, so each cell gets a volume of its own.
        self.add_volume(claim="cell-data", volume="volume-1", handle=str(uuid4().int % 10**9 + 1))
        self.reads: list[str] = []

    def add_twin_namespace(self) -> None:
        """The cell's other name exists too; its labels do not matter to the stop."""
        self.documents[f"/api/v1/namespaces/{self.new_namespace}"] = {"metadata": {"uid": str(uuid4()), "labels": {}}}

    def add_volume(self, *, claim: str, volume: str, handle: str) -> None:
        claim_uid = uuid4()
        self.documents[f"/api/v1/namespaces/{self.namespace}/persistentvolumeclaims/{claim}"] = {
            "metadata": {"uid": str(claim_uid)}, "spec": {"volumeName": volume}, "status": {"phase": "Bound"},
        }
        self.documents[f"/api/v1/persistentvolumes/{volume}"] = {
            "metadata": {"uid": str(uuid4())},
            "spec": {
                "claimRef": {"namespace": self.namespace, "name": claim, "uid": str(claim_uid)},
                "csi": {"driver": HETZNER, "volumeHandle": handle},
            },
        }

    def run_pod(self, uid: UUID, *, ip: str, claim: str = "cell-data") -> None:
        """Kubernetes now holds this Pod under the serving Pod's fixed name, with its data claim mounted."""
        self.documents[self.pod_path] = {
            "metadata": {"uid": str(uid)},
            "spec": {
                "containers": [{"name": "exomem", "volumeMounts": [{"name": "data", "mountPath": "/data"}]}],
                "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": claim}}],
            },
            "status": {"phase": "Running", "podIP": ip, "containerStatuses": [
                {"name": "exomem", "started": True, "state": {"running": {"startedAt": "2026-12-04T08:00:00Z"}}}]},
        }

    def client(self) -> httpx.AsyncClient:
        def answer(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return self._token_review(request)
            self.reads.append(request.url.path)
            document = self.documents.get(request.url.path)
            return httpx.Response(200, json=document) if document is not None else httpx.Response(404, json={})

        return httpx.AsyncClient(base_url="https://kubernetes.example.test", transport=httpx.MockTransport(answer))

    def _token_review(self, request: httpx.Request) -> httpx.Response:
        spec = json.loads(request.content)["spec"]
        pod = jwt.decode(spec["token"], options={"verify_signature": False})["pod"]
        return httpx.Response(201, json={"status": {
            "authenticated": True, "audiences": spec["audiences"],
            "user": {
                "username": f"system:serviceaccount:{self.namespace}:{SERVING_SERVICE_ACCOUNT}", "uid": str(uuid4()),
                "extra": {
                    "authentication.kubernetes.io/pod-name": ["cell-0"], "authentication.kubernetes.io/pod-uid": [pod],
                },
            },
        }})


@dataclass
class World:
    """One cell with a protected binding, the route over the executor's role, and a way to read the row as its owner."""

    cell: str
    binding_id: UUID
    kube: Kubernetes
    pool: asyncpg.Pool
    owner_dsn: str
    app: Starlette

    async def register(
        self, pod: UUID, key: Ed25519PrivateKey, *, token_lifetime: int = 600, client: str = "192.0.2.1",
    ) -> httpx.Response:
        """What a serving Pod sends: its token, the key it holds and the proof that it holds it."""
        token = jwt.encode(
            {"exp": int(time.time()) + token_lifetime, "pod": str(pod), "jti": str(uuid4())},
            "fixture-only-token-accepted-by-fake-api", algorithm="HS256",
        )
        body = registration_request(key, pod_uid=str(pod), token=token.encode("ascii"))
        transport = httpx.ASGITransport(app=self.app, client=(client, 12345))
        async with httpx.AsyncClient(transport=transport, base_url=EXECUTOR) as http:
            return await http.post(REGISTRATION_PATH, json=body, headers={"Authorization": f"Bearer {token}"})

    async def row(self) -> asyncpg.Record:
        """The cell's serving registration, read as the schema's owner: the executor cannot read the Pod address."""
        connection = await asyncpg.connect(self.owner_dsn)
        try:
            return await connection.fetchrow(
                "SELECT import_serving_pod_uid, host(import_serving_pod_ip) AS pod_ip, import_serving_registration_id,"
                " import_serving_reply_key, import_serving_reply_until FROM exomem_cloud_cells WHERE cell_id = $1",
                self.cell,
            )
        finally:
            await connection.close()


def _public_key(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


@asynccontextmanager
async def _world(cell_db: CellDatabase, *, enrolled: bool = True, store: type[ServingRegistrations] = ServingRegistrations,
                 concurrency: int = 4) -> AsyncIterator[World]:
    """A cell that the executor bound to its volume and, when `enrolled`, enrolled for protected imports."""
    cell = b32encode(uuid4().bytes[:10]).decode().lower()
    kube = Kubernetes(cell)
    owner_dsn = cell_db.dsn(role="substrate_owner")
    owner = await asyncpg.connect(owner_dsn)
    try:
        await owner.execute(
            "INSERT INTO exomem_cloud_cells(cell_id, tenant_id, desired_state) VALUES($1, $2, 'stopped')",
            cell, await insert_tenant(owner, cell),
        )
    finally:
        await owner.close()
    async with asyncpg.create_pool(cell_db.dsn(role="exomem_executor"), min_size=1, max_size=6) as pool, kube.client() as api:
        binding = await StorageBindings(StorageBindingJournal(pool), api, lambda _cell: kube.namespaces).bind(cell)
        if enrolled:
            # The executor alone enrols a cell: the permanent legacy fence, then its retirement, then the binding.
            for column, value in (("legacy_imports_fenced_at", "now()"), ("legacy_import_retirement_evidence_id", "gen_random_uuid()")):
                await pool.execute(f"UPDATE exomem_cloud_cells SET {column} = {value} WHERE cell_id = $1", cell)
            await pool.execute(
                "UPDATE exomem_cloud_cells SET import_storage_binding_id = $2 WHERE cell_id = $1",
                cell, binding.storage_binding_id,
            )
        route = protected_import_registration_route(
            api=api, audience=AUDIENCE, cell_namespaces=lambda _cell: kube.namespaces, store=store(pool),
            concurrency=concurrency, observe=lambda _outcome, _seconds: None,
        )
        yield World(cell, binding.storage_binding_id, kube, pool, owner_dsn, Starlette(routes=[route]))


async def test_a_new_serving_pod_on_its_bound_storage_registers_and_renews_one_generation(cell_db) -> None:
    pod, key = uuid4(), Ed25519PrivateKey.generate()

    async with _world(cell_db) as world:
        world.kube.run_pod(pod, ip="10.42.0.7")

        installed = await world.register(pod, key, token_lifetime=600)
        row = await world.row()

        assert installed.status_code == 200 and installed.headers["Cache-Control"] == "no-store"
        assert (row["import_serving_pod_uid"], row["pod_ip"], row["import_serving_reply_key"]) == (
            pod, "10.42.0.7", _public_key(key),
        )
        assert installed.json() == {
            "pod_uid": str(pod), "storage_binding_id": str(world.binding_id),
            "registration_id": str(row["import_serving_registration_id"]),
            "expires_at": int(row["import_serving_reply_until"].timestamp()),
        }
        generation, first_expiry = row["import_serving_registration_id"], row["import_serving_reply_until"]

        # The container restarts and registers again with the key that its Pod's memory volume kept.
        world.kube.reads.clear()
        renewed = await world.register(pod, key, token_lifetime=1200)
        row = await world.row()

        assert renewed.status_code == 200
        assert row["import_serving_registration_id"] == generation
        assert row["import_serving_reply_until"] > first_expiry
        # The storage chain is walked when a generation installs; a renewal confirms only that the Pod is still live.
        assert world.kube.reads == [
            f"/api/v1/namespaces/{world.kube.namespace}", f"/api/v1/namespaces/{world.kube.new_namespace}",
            world.kube.pod_path,
        ]

        # A late renewal that carries an older token never shortens the registration.
        longest = row["import_serving_reply_until"]
        assert (await world.register(pod, key, token_lifetime=60)).status_code == 200
        assert (await world.row())["import_serving_reply_until"] == longest


async def test_a_replacement_pod_withdraws_the_old_registration_and_the_old_pod_cannot_take_it_back(cell_db) -> None:
    old, middle, new = uuid4(), uuid4(), uuid4()
    keys = {pod: Ed25519PrivateKey.generate() for pod in (old, middle, new)}

    class InstallHeldForOnePod(ServingRegistrations):
        """Holds one Pod's install after the route has read Kubernetes, so the row can move before it writes."""

        held: UUID | None = None
        reached = asyncio.Event()
        release = asyncio.Event()

        async def install(self, target, *, pod_uid, **arguments):
            if pod_uid == self.held:
                self.reached.set()
                await self.release.wait()
            return await super().install(target, pod_uid=pod_uid, **arguments)

    async with _world(cell_db, store=InstallHeldForOnePod) as world:
        world.kube.run_pod(old, ip="10.42.0.7")
        assert (await world.register(old, keys[old])).status_code == 200
        first = await world.row()
        # A Pod that Kubernetes is already deleting cannot extend its registration, even with a token that still verifies.
        world.kube.documents[world.kube.pod_path]["metadata"]["deletionTimestamp"] = "2026-12-04T08:00:00Z"
        terminating = await world.register(old, keys[old])
        assert terminating.status_code == 403 and terminating.json() == {"code": "IMPORT_REGISTRATION_POD_REFUSED"}
        assert await world.row() == first
        owner = await asyncpg.connect(world.owner_dsn)
        try:
            # An import that took its recipient under the old Pod's registration.
            import_id = await owner.fetchval(
                "INSERT INTO exomem_cloud_imports(cell_id, kind, declared_bytes, declared_files, import_storage_binding_id,"
                " verified_recipient, verified_recipient_registration_id)"
                " SELECT $1, 'adopt', 0, 0, import_storage_binding_id, 'recipient-of-the-old-pod', $2"
                " FROM exomem_cloud_cells WHERE cell_id = $1 RETURNING import_id",
                world.cell, first["import_serving_registration_id"],
            )

            # Kubernetes replaces the Pod; the middle Pod reads the old registration and stops before it writes.
            InstallHeldForOnePod.held = middle
            world.kube.run_pod(middle, ip="10.42.0.8")
            stale = asyncio.create_task(world.register(middle, keys[middle], client="192.0.2.2"))
            await asyncio.wait_for(InstallHeldForOnePod.reached.wait(), 2)

            # Kubernetes replaces the Pod again, and that Pod installs first.
            world.kube.run_pod(new, ip="10.42.0.9")
            assert (await world.register(new, keys[new], client="192.0.2.3")).status_code == 200
            current = await world.row()
            InstallHeldForOnePod.release.set()
            late = await asyncio.wait_for(stale, 2)

            assert current["import_serving_pod_uid"] == new
            assert current["import_serving_registration_id"] != first["import_serving_registration_id"]
            assert late.status_code == 503
            assert await world.row() == current
            # Once Kubernetes no longer holds the middle Pod under that name, a fresh request cannot register either.
            replaced = await world.register(middle, keys[middle])
            assert replaced.status_code == 403 and replaced.json() == {"code": "IMPORT_REGISTRATION_POD_REFUSED"}
            assert await world.row() == current
            # Nor can the current Pod renew once Kubernetes holds no Pod under that name.
            del world.kube.documents[world.kube.pod_path]
            gone = await world.register(new, keys[new])
            assert gone.status_code == 403 and gone.json() == {"code": "IMPORT_REGISTRATION_POD_REFUSED"}
            assert await world.row() == current
            # The recipient that the old registration produced stays on its import row.
            assert dict(await owner.fetchrow(
                "SELECT verified_recipient, verified_recipient_registration_id FROM exomem_cloud_imports WHERE import_id = $1",
                import_id,
            )) == {
                "verified_recipient": "recipient-of-the-old-pod",
                "verified_recipient_registration_id": first["import_serving_registration_id"],
            }
        finally:
            await owner.close()


async def test_a_twin_namespace_refuses_registration_install_and_renewal(cell_db) -> None:
    pod, key = uuid4(), Ed25519PrivateKey.generate()

    async with _world(cell_db) as install_world:
        install_world.kube.run_pod(pod, ip="10.42.0.7")
        install_world.kube.add_twin_namespace()

        refused = await install_world.register(pod, key)

        assert refused.status_code == 403 and refused.json() == {"code": "IMPORT_REGISTRATION_STORAGE_REFUSED"}
        assert (await install_world.row())["import_serving_pod_uid"] is None

    async with _world(cell_db) as renewal_world:
        renewal_world.kube.run_pod(pod, ip="10.42.0.7")
        assert (await renewal_world.register(pod, key)).status_code == 200
        registered = await renewal_world.row()
        renewal_world.kube.add_twin_namespace()

        refused = await renewal_world.register(pod, key)

        assert refused.status_code == 403 and refused.json() == {"code": "IMPORT_REGISTRATION_STORAGE_REFUSED"}
        assert await renewal_world.row() == registered


async def test_a_second_key_for_the_same_pod_is_refused(cell_db) -> None:
    pod, key, other = uuid4(), Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()

    async with _world(cell_db) as world:
        world.kube.run_pod(pod, ip="10.42.0.7")
        assert (await world.register(pod, key)).status_code == 200
        registered = await world.row()

        refused = await world.register(pod, other)

        assert refused.status_code == 409 and refused.json() == {"code": "IMPORT_REGISTRATION_KEY_CONFLICT"}
        assert await world.row() == registered

        # The schema accepts a new registration ID for the same Pod and key swap (migration 0103), so the executor's
        # own statements must refuse it, even for a caller that skipped the route's check.
        store = ServingRegistrations(world.pool)
        target = await store.target(world.cell)
        assert target is not None
        expires_at = int(time.time()) + 600
        assert await store.install(
            target, pod_uid=pod, pod_ip=ipaddress.ip_address("10.42.0.7"), key=_public_key(other),
            expires_at=expires_at,
        ) is None
        assert await store.renew(target, key=_public_key(other), expires_at=expires_at) is None
        assert await world.row() == registered


async def test_a_pod_on_other_storage_or_an_unenrolled_cell_never_registers(cell_db) -> None:
    pod, key = uuid4(), Ed25519PrivateKey.generate()

    async with _world(cell_db) as enrolled:
        # The Pod mounts a claim that is bound to a volume the cell's binding never named.
        enrolled.kube.add_volume(claim="other-data", volume="volume-2", handle=str(uuid4().int % 10**9 + 1))
        enrolled.kube.run_pod(pod, ip="10.42.0.7", claim="other-data")

        other_storage = await enrolled.register(pod, key)

        assert other_storage.status_code == 403
        assert other_storage.json() == {"code": "IMPORT_REGISTRATION_STORAGE_REFUSED"}
        assert (await enrolled.row())["import_serving_pod_uid"] is None

    async with _world(cell_db, enrolled=False) as unenrolled:
        unenrolled.kube.run_pod(pod, ip="10.42.0.7")

        not_enrolled = await unenrolled.register(pod, key)

        assert not_enrolled.status_code == 503
        assert (await unenrolled.row())["import_serving_pod_uid"] is None


async def test_concurrent_installs_from_one_pod_leave_one_generation_and_one_key(cell_db) -> None:
    class InstallsMeetBeforeWriting(ServingRegistrations):
        """Both requests have read the empty registration before either writes: the container's retry overlaps."""

        meeting = asyncio.Barrier(2)

        async def install(self, target, **arguments):
            await self.meeting.wait()
            return await super().install(target, **arguments)

    pod, key = uuid4(), Ed25519PrivateKey.generate()
    async with _world(cell_db, store=InstallsMeetBeforeWriting) as world:
        world.kube.run_pod(pod, ip="10.42.0.7")

        first, second = await asyncio.gather(
            world.register(pod, key, token_lifetime=600), world.register(pod, key, token_lifetime=900),
        )
        row = await world.row()

        assert (first.status_code, second.status_code) == (200, 200)
        assert first.json()["registration_id"] == second.json()["registration_id"] == str(row["import_serving_registration_id"])

    # Two keys from one Pod: one wins, and the loser is told of the conflict instead of being asked to retry.
    pod, keys = uuid4(), (Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate())
    async with _world(cell_db, store=InstallsMeetBeforeWriting) as world:
        world.kube.run_pod(pod, ip="10.42.0.7")

        answers = await asyncio.gather(*(world.register(pod, other) for other in keys))
        row = await world.row()

        assert sorted(answer.status_code for answer in answers) == [200, 409]
        winner = next(other for other, answer in zip(keys, answers, strict=True) if answer.status_code == 200)
        assert row["import_serving_reply_key"] == _public_key(winner)
