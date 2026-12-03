"""Read exact ciphertext ranges for one authenticated protected pack worker."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass

import httpx

from .cloud_export import VERIFY_BLOCK_BYTES
from .cloud_worker_identity import BoundWorker, authenticate_worker


@dataclass(frozen=True, slots=True)
class CommittedExport:
    object_key: str
    version_id: str
    ciphertext_bytes: int


class ReadbackRefused(Exception):
    """The request or response differs from the committed ciphertext range."""


class ReadbackUnavailable(Exception):
    """The protected storage read did not return usable evidence in time."""


def _require_current_attempt(deadline: float, active: Callable[[], bool]) -> None:
    if not active():
        raise ReadbackRefused
    if asyncio.get_running_loop().time() >= deadline:
        raise ReadbackUnavailable


async def open_readback(
    *, kubernetes_api: httpx.AsyncClient, storage: httpx.AsyncClient, worker_token: str, expected_worker: BoundWorker,
    audience: str, archive: CommittedExport, deadline: float,
    sign_read: Callable[[CommittedExport, str], httpx.Request], active: Callable[[], bool],
) -> _AuthenticatedReadback:
    """Open a reader for one private connection after checking its bound Pod token.

    The executor obtains the worker and committed object from its current attempt.
    Its signer uses the scoped credential in the storage request headers.
    The private connection serves one read at a time and cancels pending reads
    when the executor retires the attempt. `active` reads that local signal.
    """
    if (not archive.object_key or not archive.version_id or type(archive.ciphertext_bytes) is not int
            or archive.ciphertext_bytes <= 0):
        raise ReadbackRefused
    _require_current_attempt(deadline, active)
    await authenticate_worker(kubernetes_api, worker_token, expected_worker, audience=audience, deadline=deadline)
    _require_current_attempt(deadline, active)
    return _AuthenticatedReadback(storage, archive, deadline, sign_read, active)


@dataclass(frozen=True, slots=True)
class _AuthenticatedReadback:
    storage: httpx.AsyncClient
    archive: CommittedExport
    deadline: float
    sign_read: Callable[[CommittedExport, str], httpx.Request]
    active: Callable[[], bool]

    async def read(self, offset: int, length: int) -> bytes:
        if (type(offset) is not int or type(length) is not int or not 1 <= length <= VERIFY_BLOCK_BYTES
                or not 0 <= offset <= self.archive.ciphertext_bytes - length):
            raise ReadbackRefused
        _require_current_attempt(self.deadline, self.active)
        last = offset + length - 1
        request_range = f"bytes={offset}-{last}"
        content_range = f"bytes {offset}-{last}/{self.archive.ciphertext_bytes}"
        try:
            request = self.sign_read(self.archive, request_range)
            # HTTPX logs request URLs. This request permits only the ordinary
            # version selector in the query and carries authentication in headers.
            if (request.method != "GET" or request.url.scheme != "https" or request.url.userinfo or request.url.fragment
                    or request.url.params.multi_items() != [("versionId", self.archive.version_id)]
                    or request.headers.get("Range") != request_range
                    or request.headers.get("Accept-Encoding") != "identity" or "Authorization" not in request.headers):
                raise ReadbackRefused
            _require_current_attempt(self.deadline, self.active)
            body = bytearray()
            async with asyncio.timeout_at(self.deadline), aclosing(await self.storage.send(
                request, stream=True, auth=None, follow_redirects=False,
            )) as response:
                if response.status_code == 429 or response.status_code >= 500:
                    raise ReadbackUnavailable
                if (response.status_code != 206 or response.headers.get("X-Amz-Version-Id") != self.archive.version_id
                        or response.headers.get("Content-Range") != content_range
                        or response.headers.get("Content-Length") != str(length)
                        or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                    raise ReadbackRefused
                async for chunk in response.aiter_raw(chunk_size=64 * 1024):
                    if len(body) + len(chunk) > length:
                        raise ReadbackRefused
                    body.extend(chunk)
        except (TimeoutError, httpx.HTTPError, ValueError):
            # Keep provider URLs and authentication headers out of diagnostics.
            raise ReadbackUnavailable from None
        if len(body) != length:
            raise ReadbackUnavailable
        data = bytes(body)
        _require_current_attempt(self.deadline, self.active)
        return data
