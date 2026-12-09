"""The executor's protected storage binding (contain-cloud-controller-compromise D4, "Mounted storage evidence").

Kubernetes is a mock transport that serves provider-shaped objects, and the journal is an in-memory store
(`tests/_cloud_volumes.py`).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest

from evermatter.cloud_restore_executor import PermissionRefused, PermissionUnavailable
from evermatter.cloud_restore_worker import worker_names
from evermatter.cloud_storage_binding import (
    StorageBindings,
    VolumeIdentity,
    journal_volume,
    read_cell_volume,
)
from tests._cloud_volumes import (
    CELL,
    NAMESPACE,
    OTHER_CELL,
    Cluster,
    Store,
    lvm_uuid,
    topolvm_cluster,
)

NAMESPACES = (NAMESPACE, f"evm-cell-{CELL}")


def _read(cluster: Cluster) -> VolumeIdentity:
    return asyncio.run(read_cell_volume(cluster.client(), CELL, namespaces=NAMESPACES, claim_name="cell-data"))


def _renamed(cluster: Cluster) -> Cluster:
    """The same cell created under the new namespace name (rename-stored-identifiers-to-evermatter D7)."""
    cluster.documents = json.loads(json.dumps(cluster.documents).replace(NAMESPACE, NAMESPACES[1]))
    return cluster


def test_a_cell_namespace_under_either_name_is_read_and_a_twin_is_refused() -> None:
    legacy = _read(topolvm_cluster())
    renamed = _read(_renamed(topolvm_cluster()))
    assert renamed.physical_device_id == legacy.physical_device_id

    twin = topolvm_cluster()
    twin.documents[f"/api/v1/namespaces/{NAMESPACES[1]}"] = twin.documents[f"/api/v1/namespaces/{NAMESPACE}"]
    with pytest.raises(PermissionRefused, match="both of its names"):
        _read(twin)

    absent = topolvm_cluster()
    del absent.documents[f"/api/v1/namespaces/{NAMESPACE}"]
    with pytest.raises(PermissionRefused, match="no namespace for the cell"):
        _read(absent)


def test_a_failed_namespace_read_is_never_taken_as_absent() -> None:
    cluster = _renamed(topolvm_cluster())

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/api/v1/namespaces/{NAMESPACE}":
            return httpx.Response(403, json={})
        document = cluster.documents.get(request.url.path)
        return httpx.Response(200, json=document) if document is not None else httpx.Response(404, json={})

    client = httpx.AsyncClient(base_url="https://kubernetes.example", transport=httpx.MockTransport(answer))
    with pytest.raises(PermissionUnavailable):
        asyncio.run(read_cell_volume(client, CELL, namespaces=NAMESPACES, claim_name="cell-data"))


def test_a_topolvm_volume_is_read_with_its_physical_uuid_and_origin_chain() -> None:
    cluster = topolvm_cluster()

    volume = _read(cluster)

    assert volume.physical_device_id == f"topolvm:{lvm_uuid('c')}"
    assert volume.lineage == (lvm_uuid("s"), lvm_uuid("v"))
    assert (volume.namespace_uid, volume.claim_uid, volume.volume_uid) == (
        cluster.namespace_uid, cluster.claim_uid, cluster.volume_uid,
    )


def test_a_hetzner_volume_is_its_csi_handle() -> None:
    volume = _read(Cluster(driver="csi.hetzner.cloud", handle="1234"))

    assert volume.physical_device_id == "hetzner:1234"


def test_a_claim_that_names_another_cells_volume_is_refused() -> None:
    # A compromised controller rewrites its own claim to point at a volume that another claim holds.
    cluster = topolvm_cluster()
    cluster.documents["/api/v1/persistentvolumes/pvc-aaaa"]["spec"]["claimRef"]["uid"] = str(uuid4())

    with pytest.raises(PermissionRefused, match="does not name the cell's claim"):
        _read(cluster)


def test_a_namespace_that_another_cell_owns_is_refused() -> None:
    with pytest.raises(PermissionRefused, match="not the cell's namespace"):
        _read(Cluster(cell=OTHER_CELL))


def test_a_logical_volume_that_the_volume_does_not_name_is_refused() -> None:
    cluster = topolvm_cluster()
    cluster.documents["/apis/topolvm.io/v1/logicalvolumes/pvc-aaaa"]["status"]["volumeID"] = "pvc-bbbb"

    with pytest.raises(PermissionRefused, match="not the one the cell's volume names"):
        _read(cluster)


def test_a_volume_on_a_provider_the_executor_cannot_verify_is_refused() -> None:
    with pytest.raises(PermissionRefused, match="provider whose volumes"):
        _read(Cluster(driver="ebs.csi.aws.com"))


def test_a_hetzner_handle_that_is_not_a_volume_number_is_refused_before_anything_records_it() -> None:
    # Substrate signs the physical device ID as it is, so a malformed identifier must stop here.
    with pytest.raises(PermissionRefused, match="no valid provider identity"):
        _read(Cluster(driver="csi.hetzner.cloud", handle="volume-one"))


def test_a_topolvm_physical_uuid_that_is_not_an_lvm_uuid_is_refused_before_anything_records_it() -> None:
    cluster = topolvm_cluster()
    cluster.logical_volume("pvc-aaaa", volume_id="pvc-aaaa", physical="not-an-lvm-uuid", source="snap-1")

    with pytest.raises(PermissionRefused, match="no valid provider identity"):
        _read(cluster)


def _bindings(cluster: Cluster, store: Store) -> StorageBindings:
    return StorageBindings(store, cluster.client(), lambda cell_id: (f"exo-cell-{cell_id}", f"evm-cell-{cell_id}"))


@dataclass(frozen=True)
class _Fence:
    storage_binding_id: UUID
    cell_id: str = CELL


def _expected(store: Store, binding_id: UUID, cell_id: str = CELL) -> VolumeIdentity:
    return asyncio.run(journal_volume(store, _Fence(binding_id, cell_id)))


def test_the_binding_names_the_volume_that_the_provider_objects_name() -> None:
    cluster, store = topolvm_cluster(), Store()

    binding = asyncio.run(_bindings(cluster, store).bind(CELL))

    assert _expected(store, binding.storage_binding_id) == _read(cluster)
    assert asyncio.run(_bindings(cluster, store).bind(CELL)) == binding


def test_a_volume_that_replaced_the_bound_one_is_not_bound_without_an_advance() -> None:
    # The claim now points at a volume that the controller (or a fault) put there; binding it again must not follow it.
    cluster, store = topolvm_cluster(), Store()
    asyncio.run(_bindings(cluster, store).bind(CELL))
    cluster.logical_volume("pvc-new", volume_id="pvc-new", physical=lvm_uuid("n"))
    cluster.set_volume(driver="topolvm.io", handle="pvc-new", name="pvc-new")

    with pytest.raises(PermissionRefused, match="not the one its protected binding names"):
        asyncio.run(_bindings(cluster, store).bind(CELL))


def test_an_advance_moves_the_binding_to_the_replacement_and_the_old_binding_refuses() -> None:
    cluster, store = topolvm_cluster(), Store()
    old = asyncio.run(_bindings(cluster, store).bind(CELL))
    cluster.logical_volume("pvc-new", volume_id="pvc-new", physical=lvm_uuid("n"))
    cluster.set_volume(driver="topolvm.io", handle="pvc-new", name="pvc-new")

    new = asyncio.run(_bindings(cluster, store).advance(CELL))

    assert new.storage_binding_id != old.storage_binding_id
    assert _expected(store, new.storage_binding_id).physical_device_id == f"topolvm:{lvm_uuid('n')}"
    with pytest.raises(PermissionRefused, match="replaced this writer's volume"):
        _expected(store, old.storage_binding_id)
    assert asyncio.run(_bindings(cluster, store).advance(CELL)) == new


def test_an_advance_without_a_replaced_volume_refuses() -> None:
    # The same volume under the same claim is not a replacement, whatever else changed around it.
    cluster, store = topolvm_cluster(), Store()
    asyncio.run(_bindings(cluster, store).bind(CELL))
    cluster.documents["/apis/topolvm.io/v1/logicalvolumes/pvc-aaaa"]["status"]["physicalUUID"] = lvm_uuid("x")

    with pytest.raises(PermissionRefused, match="has not replaced"):
        asyncio.run(_bindings(cluster, store).advance(CELL))


def test_a_fence_with_a_missing_or_another_cells_binding_refuses() -> None:
    cluster, store = topolvm_cluster(), Store()
    binding = asyncio.run(_bindings(cluster, store).bind(CELL))

    with pytest.raises(PermissionRefused, match="holds no storage binding"):
        _expected(store, uuid4())
    with pytest.raises(PermissionRefused, match="another cell"):
        _expected(store, binding.storage_binding_id, OTHER_CELL)


def test_the_restore_worker_is_named_in_the_cell_namespace_that_exists() -> None:
    fence = SimpleNamespace(cell_id=CELL, writer_id=uuid4())
    for cluster, expected in ((topolvm_cluster(), NAMESPACE), (_renamed(topolvm_cluster()), NAMESPACES[1])):
        names = asyncio.run(worker_names(cluster.client(), fence, lambda _cell: NAMESPACES))
        assert names.namespace == expected
