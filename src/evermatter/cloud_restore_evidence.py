"""The executor's evidence of the storage that a Pod has mounted (contain-cloud-controller-compromise D4).

`read_mounted_pod` reads the Pod-to-disk chain from the Kubernetes API with the executor's own identity: the Pod
that the caller expects, its container's one mount at the expected path (no subPath, the required mode), the
claim that mount names, the volume that claim is bound to and, for TopoLVM, the LogicalVolume with its physical
UUID and origin chain. A restore and a serving registration both build their expectation and compare the volume
with a protected binding. `MountEvidenceReader` is the restore issuer's `physical_device_id`: it returns the
provider-qualified physical device only when the worker Pod that the journal admitted mounts the journal's volume.

`cellctl` cannot alter that chain. The Pod's volumes are immutable and its UID is pinned by the journal, and the
chart's admission rules and RBAC deny `cellctl` the writes that would repoint a claim, a volume, a
LogicalVolume or a snapshot. A faulty kubelet or storage driver is outside the model: it would mount another
volume than the API object names.
Every read is bounded and the whole exchange runs under one deadline.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import NamedTuple
from urllib.parse import quote
from uuid import UUID

import httpx

from .cloud_kubernetes import field, kubernetes_object, require_cell_namespace
from .cloud_restore_executor import Fence, PermissionRefused, PermissionUnavailable, WorkerNames
from .cloud_storage_binding import BindingStore, VolumeIdentity, journal_volume, read_cell_volume

_DEADLINE_SECONDS = 2.0


def _items(document: object, *path: str) -> list[dict]:
    items = field(document, *path)
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _mounted_claim(pod: dict, *, container: str, mount_path: str, read_only: bool) -> str:
    """The name of the claim at the container's one mount of `mount_path`, which must have the required mode."""
    containers = [item for item in _items(pod, "spec", "containers") if item.get("name") == container]
    mounts = [mount for mount in _items(containers[0], "volumeMounts") if mount.get("mountPath") == mount_path] \
        if len(containers) == 1 else []
    if len(mounts) != 1 or mounts[0].get("subPath") or mounts[0].get("subPathExpr"):
        raise PermissionRefused("the worker does not mount a whole volume at its data path")
    volumes = [volume for volume in _items(pod, "spec", "volumes") if volume.get("name") == mounts[0].get("name")]
    source = field(volumes[0], "persistentVolumeClaim") if len(volumes) == 1 else None
    claim_name = field(source, "claimName")
    if not isinstance(claim_name, str) or not claim_name:
        raise PermissionRefused("the worker's data mount is not a claim")
    if (bool(mounts[0].get("readOnly")) or bool(field(source, "readOnly"))) != read_only:
        raise PermissionRefused("the worker's data mount does not have the required mode")
    return claim_name


@dataclass(frozen=True, slots=True)
class PodExpectation:
    """The Pod that the caller admitted, and the mount that it must hold."""

    cell_id: str
    namespace: str
    namespaces: tuple[str, ...]
    pod_name: str
    pod_uid: UUID
    container: str
    mount_path: str
    read_only: bool


class MountedPod(NamedTuple):
    volume: VolumeIdentity
    # `status.podIP`; the caller decides whether it needs one.
    pod_ip: str | None


class PodRefused(PermissionRefused):
    """Kubernetes holds no live Pod of the admitted identity. A registration names this apart from a storage refusal."""


async def read_live_pod(api: httpx.AsyncClient, namespace: str, pod_name: str, pod_uid: UUID) -> dict:
    """The Pod that Kubernetes holds under `pod_name`, which must be `pod_uid` and must not be terminating."""
    try:
        pod = await kubernetes_object(
            api, f"/api/v1/namespaces/{quote(namespace, safe='')}/pods/{quote(pod_name, safe='')}",
            absent="Kubernetes no longer holds the worker's Pod",
        )
    except PermissionRefused as error:  # only the 404 refuses; every other failure is "unavailable"
        raise PodRefused(str(error)) from None
    if field(pod, "metadata", "uid") != str(pod_uid) or field(pod, "metadata", "deletionTimestamp"):
        raise PodRefused("the Pod that Kubernetes holds under the worker's name is not the admitted worker")
    return pod


async def read_mounted_pod(api: httpx.AsyncClient, expected: PodExpectation) -> MountedPod:
    """The volume under the expected Pod's data mount, once the Pod is running and every link names the next."""
    await require_cell_namespace(api, expected.namespaces, expected.namespace)
    pod = await read_live_pod(api, expected.namespace, expected.pod_name, expected.pod_uid)
    statuses = [item for item in _items(pod, "status", "containerStatuses") if item.get("name") == expected.container]
    if field(pod, "status", "phase") != "Running" or len(statuses) != 1 or not (
        statuses[0].get("started") is True and field(statuses[0], "state", "running")
    ):
        raise PermissionUnavailable("the worker's container is not running yet")
    claim_name = _mounted_claim(
        pod, container=expected.container, mount_path=expected.mount_path, read_only=expected.read_only,
    )
    volume = await read_cell_volume(api, expected.cell_id, namespaces=(expected.namespace,), claim_name=claim_name)
    pod_ip = field(pod, "status", "podIP")
    return MountedPod(volume, pod_ip if isinstance(pod_ip, str) and pod_ip else None)


class MountEvidenceReader:
    """The physical device under the data mount of the worker that the journal admitted for `fence`."""

    def __init__(
        self,
        *,
        kubernetes_api: httpx.AsyncClient,
        store: BindingStore,
        worker_names: Callable[[Fence], Awaitable[WorkerNames]],
        container: str,
        mount_path: str,
        read_only: bool,
        deadline_seconds: float = _DEADLINE_SECONDS,
    ) -> None:
        self._api, self._store, self._names = kubernetes_api, store, worker_names
        self._container, self._mount_path, self._read_only = container, mount_path, read_only
        self._deadline = deadline_seconds

    async def __call__(self, fence: Fence) -> str:
        try:
            async with asyncio.timeout(self._deadline):
                return await self._evidence(fence)
        except TimeoutError:
            raise PermissionUnavailable("Kubernetes did not answer in time") from None

    async def _evidence(self, fence: Fence) -> str:
        pod_uid = fence.worker_pod_uid
        if pod_uid is None:
            raise PermissionRefused("the journal holds no worker Pod for this fence")
        bound = await journal_volume(self._store, fence)
        names = await self._names(fence)
        mounted = await read_mounted_pod(self._api, PodExpectation(
            cell_id=fence.cell_id, namespace=names.namespace, namespaces=(names.namespace,), pod_name=names.pod_name,
            pod_uid=pod_uid, container=self._container, mount_path=self._mount_path, read_only=self._read_only,
        ))
        if mounted.volume != bound:
            raise PermissionRefused("the volume under the worker's data mount is not the one its protected binding names")
        return mounted.volume.physical_device_id
