"""Bounded reads of Kubernetes objects for the platform executor (contain-cloud-controller-compromise D4).

The client carries the executor's own credential and pinned cluster TLS. A missing object refuses, because the
executor then holds nothing to act on; an unreadable or oversized answer leaves the request pending.
"""

from __future__ import annotations

import json
from urllib.parse import quote

import httpx

from .cloud_restore_executor import PermissionRefused, PermissionUnavailable

_KUBERNETES_BYTES = 512 * 1024


async def kubernetes_object(api: httpx.AsyncClient, path: str, *, absent: str) -> dict:
    """The JSON object at `path`. `absent` is the refusal when Kubernetes holds no such object."""
    body = bytearray()
    try:
        async with api.stream("GET", path, follow_redirects=False) as response:
            if response.status_code == 404:
                raise PermissionRefused(absent)
            if not response.is_success:
                raise PermissionUnavailable("Kubernetes refused the read")
            async for chunk in response.aiter_bytes(chunk_size=8192):
                if len(body) + len(chunk) > _KUBERNETES_BYTES:
                    raise PermissionUnavailable("Kubernetes' reply exceeded its bound")
                body += chunk
        document = json.loads(body)
    except (httpx.HTTPError, ValueError, RecursionError):
        raise PermissionUnavailable("Kubernetes could not answer the read") from None
    if not isinstance(document, dict):
        raise PermissionUnavailable("Kubernetes returned an unreadable object")
    return document


async def cell_namespace(api: httpx.AsyncClient, names: tuple[str, ...]) -> tuple[str, dict]:
    """The one namespace of the cell among its names, and its object (rename-stored-identifiers-to-evermatter D7).

    Only a 404 counts as absent. A cell with a namespace under both names is refused: either may hold its data.
    """
    found = []
    for name in names:
        try:
            document = await kubernetes_object(api, f"/api/v1/namespaces/{quote(name, safe='')}", absent="")
        except PermissionRefused:  # kubernetes_object refuses only on a 404
            continue
        found.append((name, document))
    if len(found) > 1:
        raise PermissionRefused("the cell has a namespace under both of its names")
    if not found:
        raise PermissionRefused("Kubernetes holds no namespace for the cell")
    return found[0]


async def require_cell_namespace(api: httpx.AsyncClient, names: tuple[str, ...], namespace: str) -> None:
    """Refuse unless `namespace` is the cell's one namespace among its names (rename-stored-identifiers-to-evermatter D7)."""
    found, _ = await cell_namespace(api, names)
    if found != namespace:
        raise PermissionRefused("the Pod's namespace is not the cell's namespace")


def field(document: object, *path: str) -> object:
    """The value at `path` in nested objects, or None where any step is missing or not an object."""
    for key in path:
        document = document.get(key) if isinstance(document, dict) else None
    return document
