"""How the executor finds the node observers and what it publishes so that they trust it.

`ObserverDirectory` names the one observer Pod on a node. `CaBundlePublisher` keeps the executor's client CA in
a ConfigMap that the observers mount, so a node authenticates the executor without any other credential
(contain-cloud-controller-compromise D4, "Mounted storage evidence"). The names below are the chart's; the
observer's templates render the same ones.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
from pathlib import Path
from urllib.parse import quote

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from .cloud_kubernetes import field, kubernetes_object
from .cloud_restore_executor import PermissionRefused, PermissionUnavailable

OBSERVER_APP_LABEL = "exomem-node-observer"
OBSERVER_DAEMONSET = "exomem-node-observer"
CA_CONFIGMAP = "exomem-protected-executor-ca"
CA_BUNDLE_KEY = "ca.pem"
_PUBLISH_SECONDS = 600.0
_RETRY_SECONDS = 30.0
_WRITE_SECONDS = 3.0
# Leaves signed by the previous CA stay valid until they expire, so a rotation keeps the CA that signed them.
_BUNDLE_LIMIT = 2

logger = logging.getLogger(__name__)


class ObserverDirectory:
    """The address of the one Ready observer Pod on a node, from the Pods the DaemonSet owns."""

    def __init__(self, api: httpx.AsyncClient, *, namespace: str, port: int) -> None:
        self._api, self._namespace, self._port = api, namespace, port

    async def url(self, node_name: str) -> str:
        selectors = f"fieldSelector=spec.nodeName%3D{quote(node_name, safe='')}&labelSelector=app%3D{OBSERVER_APP_LABEL}"
        try:
            listed = await kubernetes_object(
                self._api, f"/api/v1/namespaces/{quote(self._namespace, safe='')}/pods?{selectors}",
                absent="Kubernetes holds no observer namespace",
            )
        except PermissionRefused as missing:
            raise PermissionUnavailable(str(missing)) from None
        items = listed.get("items")
        ready = [pod for pod in items if self._owned_and_ready(pod)] if isinstance(items, list) else []
        # A rollout can briefly run two observers on a node; refuse to pick one.
        address = field(ready[0], "status", "podIP") if len(ready) == 1 else None
        if not isinstance(address, str) or not address:
            raise PermissionUnavailable("the node has no single ready observer")
        host = f"[{address}]" if ":" in address else address
        return f"https://{host}:{self._port}"

    @staticmethod
    def _owned_and_ready(pod: object) -> bool:
        owners = field(pod, "metadata", "ownerReferences")
        conditions = field(pod, "status", "conditions")
        return (
            isinstance(owners, list) and isinstance(conditions, list)
            and field(pod, "metadata", "deletionTimestamp") is None
            and any(field(owner, "kind") == "DaemonSet" and field(owner, "name") == OBSERVER_DAEMONSET
                    and field(owner, "controller") is True for owner in owners)
            and any(field(condition, "type") == "Ready" and field(condition, "status") == "True"
                    for condition in conditions)
        )


def _certificates(pem: str) -> list[x509.Certificate]:
    try:
        return x509.load_pem_x509_certificates(pem.encode("ascii"))
    except (ValueError, UnicodeError):
        return []


def bundle(current: str, published: str, *, now: datetime.datetime) -> str:
    """The current CA first, then each published CA that has not expired, at most `_BUNDLE_LIMIT` in all."""
    chosen: list[x509.Certificate] = []
    for certificate in [*_certificates(current), *_certificates(published)]:
        if certificate.not_valid_after_utc > now and certificate not in chosen:
            chosen.append(certificate)
    return "".join(
        certificate.public_bytes(serialization.Encoding.PEM).decode("ascii") for certificate in chosen[:_BUNDLE_LIMIT]
    )


class CaBundlePublisher:
    """Write the executor's client CA into the observers' ConfigMap, which Helm creates and keeps."""

    def __init__(self, api: httpx.AsyncClient, *, namespace: str, ca_file: Path) -> None:
        self._api, self._ca_file = api, ca_file
        self._path = f"/api/v1/namespaces/{quote(namespace, safe='')}/configmaps/{CA_CONFIGMAP}"

    async def publish(self) -> bool:
        """Whether the ConfigMap now holds the current bundle. One retry when another write won the version."""
        for _attempt in (1, 2):
            document = await kubernetes_object(self._api, self._path, absent="the CA ConfigMap does not exist")
            data = document.get("data")
            published = data.get(CA_BUNDLE_KEY, "") if isinstance(data, dict) else ""
            wanted = bundle(
                self._ca_file.read_text(encoding="ascii"), published if isinstance(published, str) else "",
                now=datetime.datetime.now(datetime.UTC),
            )
            if not wanted:
                return False
            if wanted == published:
                return True
            reply = await self._api.put(
                self._path, json={**document, "data": {**(data if isinstance(data, dict) else {}), CA_BUNDLE_KEY: wanted}},
                timeout=_WRITE_SECONDS, follow_redirects=False,
            )
            if reply.status_code != 409:
                return reply.is_success
        return False

    async def run(self) -> None:
        """Publish at start and every ten minutes. A failed pass is logged and tried again; it never stops the service."""
        while True:
            try:
                published = await self.publish()
            except (OSError, ValueError, PermissionRefused, PermissionUnavailable, httpx.HTTPError) as error:
                published = False
                logger.warning("observer CA publication failed: %s", type(error).__name__)
            else:
                if not published:
                    logger.warning("observer CA publication did not complete")
            await asyncio.sleep(_PUBLISH_SECONDS if published else _RETRY_SECONDS)
