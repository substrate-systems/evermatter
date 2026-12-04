"""The executor's mounted-storage evidence for a restore worker (contain-cloud-controller-compromise D4).

`MountEvidenceReader` is the issuer's `mount_evidence`. It finds where Kubernetes says the admitted worker
runs, asks that node's observer (`cloud_node_observer`) over mutually authenticated TLS, and returns the
mount only when the node's reply matches the expectation: its fresh challenge, the node and boot Kubernetes
reports, the Pod and container, the path, the mode and the provider binding. A reply that differs refuses.
A node that does not answer in time leaves the request pending without taking the capacity that healthy
nodes need.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import ssl
from collections.abc import Awaitable, Callable
from typing import NamedTuple
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from .cloud_node_observation import (
    OBSERVATION_PATH,
    REPLY_MAX_BYTES,
    MountPath,
    Observation,
    ObservationRequest,
    Refusal,
    StorageBinding,
)
from .cloud_restore_executor import (
    Fence,
    MountEvidence,
    PermissionRefused,
    PermissionUnavailable,
    WorkerNames,
)

_KUBERNETES_BYTES = 512 * 1024
_DEADLINE_SECONDS = 2.0


class ExpectedMount(NamedTuple):
    """What the executor requires of one of the worker's mounts, from its protected journal and the provider."""

    mount_path: MountPath
    read_only: bool
    binding: StorageBinding


class Placement(NamedTuple):
    """Where Kubernetes says the worker's container runs."""

    node_name: str
    boot_id: str
    container_id: str


def observer_tls_context(*, ca_file: str, cert_file: str, key_file: str) -> ssl.SSLContext:
    """The executor's side of the node channel: trust only the observer CA and present the executor's certificate."""
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=ca_file)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(cert_file, key_file)
    return context


async def _kubernetes_object(api: httpx.AsyncClient, path: str) -> dict:
    body = bytearray()
    try:
        async with api.stream("GET", path, follow_redirects=False) as response:
            if response.status_code == 404:
                raise PermissionRefused("Kubernetes no longer holds the worker's Pod or node")
            if not response.is_success:
                raise PermissionUnavailable("Kubernetes refused the placement read")
            async for chunk in response.aiter_bytes(chunk_size=8192):
                if len(body) + len(chunk) > _KUBERNETES_BYTES:
                    raise PermissionUnavailable("Kubernetes' placement reply exceeded its bound")
                body += chunk
        document = json.loads(body)
    except (httpx.HTTPError, ValueError, RecursionError):
        raise PermissionUnavailable("Kubernetes could not answer the placement read") from None
    if not isinstance(document, dict):
        raise PermissionUnavailable("Kubernetes returned an unreadable placement")
    return document


def _field(document: object, *path: str) -> object:
    for key in path:
        document = document.get(key) if isinstance(document, dict) else None
    return document


async def read_placement(api: httpx.AsyncClient, names: WorkerNames, *, pod_uid: str, container: str) -> Placement:
    """The node, its boot and the running container of the admitted worker, as the kubelet reported them."""
    pod = await _kubernetes_object(
        api, f"/api/v1/namespaces/{quote(names.namespace, safe='')}/pods/{quote(names.pod_name, safe='')}",
    )
    if _field(pod, "metadata", "uid") != pod_uid:
        raise PermissionRefused("the Pod that Kubernetes holds under the worker's name is another Pod")
    node_name = _field(pod, "spec", "nodeName")
    statuses = _field(pod, "status", "containerStatuses")
    running = [
        status for status in statuses if isinstance(status, dict) and status.get("name") == container
    ] if isinstance(statuses, list) else []
    # The kubelet writes `<runtime>://<ID>`; the observer verifies the ID against its own runtime.
    container_id = running[0].get("containerID", "").partition("://")[2] if len(running) == 1 else ""
    if not isinstance(node_name, str) or not node_name or not container_id or not _field(running[0], "state", "running"):
        raise PermissionUnavailable("the worker's container is not running on a node yet")
    node = await _kubernetes_object(api, f"/api/v1/nodes/{quote(node_name, safe='')}")
    boot_id = _field(node, "status", "nodeInfo", "bootID")
    if _field(node, "metadata", "name") != node_name or not isinstance(boot_id, str):
        raise PermissionUnavailable("Kubernetes did not report the worker's node boot")
    return Placement(node_name, boot_id, container_id)


class _NodeShare:
    """One node's slice of the observer capacity, kept only while a request holds or awaits it."""

    __slots__ = ("holders", "semaphore")

    def __init__(self, limit: int) -> None:
        self.semaphore = asyncio.Semaphore(limit)
        self.holders = 0


class MountEvidenceReader:
    """The mount evidence of the worker that the journal admitted for `fence`.

    Capacity is bounded per node and overall, and every wait for it counts against the same deadline as the
    node's answer. A node holds at most `per_node_limit` of the `total_limit` slots, so a node that never
    answers cannot take the slots that healthy nodes need. Its requests wait, then fail as unavailable.
    """

    def __init__(
        self,
        *,
        kubernetes_api: httpx.AsyncClient,
        observer: httpx.AsyncClient,
        observer_url: Callable[[str], str],
        worker_names: Callable[[Fence], WorkerNames],
        container: str,
        expected: Callable[[Fence], Awaitable[ExpectedMount]],
        total_limit: int = 8,
        per_node_limit: int = 2,
        deadline_seconds: float = _DEADLINE_SECONDS,
    ) -> None:
        if not 1 <= per_node_limit < total_limit:
            raise ValueError("a node's share of the observer capacity must be smaller than the whole")
        self._api, self._observer, self._url, self._names = kubernetes_api, observer, observer_url, worker_names
        self._container, self._expected, self._deadline = container, expected, deadline_seconds
        self._total = asyncio.Semaphore(total_limit)
        self._per_node_limit = per_node_limit
        self._shares: dict[str, _NodeShare] = {}

    async def __call__(self, fence: Fence) -> MountEvidence:
        try:
            async with asyncio.timeout(self._deadline):
                return await self._evidence(fence)
        except TimeoutError:
            raise PermissionUnavailable("the node observer did not answer in time") from None

    async def _evidence(self, fence: Fence) -> MountEvidence:
        pod_uid = fence.worker_pod_uid
        if pod_uid is None:
            raise PermissionRefused("the journal holds no worker Pod for this fence")
        expected = await self._expected(fence)
        placement = await read_placement(
            self._api, self._names(fence), pod_uid=str(pod_uid), container=self._container,
        )
        request = ObservationRequest(
            challenge=secrets.token_hex(16), pod_uid=str(pod_uid), container_id=placement.container_id,
            mount_path=expected.mount_path, binding=expected.binding,
        )
        reply = await self._ask(placement.node_name, request)
        self._check(reply, request, placement, expected)
        return MountEvidence(expected.binding.physical_device_id, reply.fingerprint)

    async def _ask(self, node_name: str, request: ObservationRequest) -> Observation:
        share = self._shares.setdefault(node_name, _NodeShare(self._per_node_limit))
        share.holders += 1
        try:
            # Wait for the node's own share first, so that waiting on a dead node never holds an overall slot.
            async with share.semaphore, self._total:
                return await self._post(node_name, request)
        finally:
            share.holders -= 1
            if share.holders == 0:
                del self._shares[node_name]

    async def _post(self, node_name: str, request: ObservationRequest) -> Observation:
        reply = bytearray()
        try:
            # The certificate must name this node: the executor connects by address but verifies the node's name.
            async with self._observer.stream(
                "POST", self._url(node_name) + OBSERVATION_PATH, content=request.model_dump_json().encode(),
                headers={"content-type": "application/json"}, extensions={"sni_hostname": node_name},
                follow_redirects=False,
            ) as response:
                async for chunk in response.aiter_bytes(chunk_size=REPLY_MAX_BYTES):
                    if len(reply) + len(chunk) > REPLY_MAX_BYTES:
                        raise PermissionUnavailable("the node observer's reply exceeded its bound")
                    reply += chunk
                status = response.status_code
        except httpx.HTTPError:
            raise PermissionUnavailable("the node observer could not be reached") from None
        try:
            if status == 200:
                return Observation.model_validate_json(reply)
            reason = Refusal.model_validate_json(reply).reason
        except ValidationError:
            raise PermissionUnavailable("the node observer returned an unreadable reply") from None
        if status == 409:
            raise PermissionRefused(f"the node contradicts the expected mount: {reason}")
        raise PermissionUnavailable(f"the node could not observe the mount: {reason}")

    @staticmethod
    def _check(reply: Observation, request: ObservationRequest, placement: Placement, expected: ExpectedMount) -> None:
        # One comparison over every fact the reply binds; any difference means the node saw something else.
        observed = (reply.challenge, reply.node_name, reply.boot_id, reply.pod_uid, reply.container_id,
                    reply.mount_path, reply.binding, reply.fingerprint.read_only)
        required = (request.challenge, placement.node_name, placement.boot_id, request.pod_uid, placement.container_id,
                    expected.mount_path, expected.binding, expected.read_only)
        if observed != required:
            raise PermissionRefused("the node's reply does not match the expected worker, node and mount")
