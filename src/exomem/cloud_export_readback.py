"""Read exact ciphertext ranges for one authenticated protected pack worker."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from .cloud_export_protocol import VERIFY_BLOCK_BYTES

# S3 SigV4 defines these authentication headers, including the optional STS token.
_SIGNATURE_HEADERS = frozenset({"authorization", "x-amz-date", "x-amz-content-sha256", "x-amz-security-token"})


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


def open_readback(
    *, storage: httpx.AsyncClient, archive: CommittedExport, staging_bucket_url: httpx.URL, deadline: float,
    sign_read: Callable[[str, str], httpx.Headers], active: Callable[[], bool],
) -> _AuthenticatedReadback:
    """Open a reader for the committed object of one attempt that the route has already authenticated.

    The route authenticates every range request itself, through a cached TokenReview of the pack Pod bound to the
    attempt (P-g), and takes the committed object from that attempt. The bucket URL comes from pinned settings and
    the signer adds the credential headers. `active` reads the local signal that retires the attempt.
    """
    # S3's literal null version can be overwritten when versioning is suspended.
    if (not archive.version_id or archive.version_id == "null" or type(archive.ciphertext_bytes) is not int
            or archive.ciphertext_bytes <= 0 or any(part in ("", ".", "..") for part in archive.object_key.split("/"))):
        raise ReadbackRefused
    # The existing staging client uses path-style requests with one bucket segment.
    bucket = staging_bucket_url.raw_path.removesuffix(b"/")
    if (staging_bucket_url.scheme != "https" or not staging_bucket_url.host or staging_bucket_url.userinfo
            or staging_bucket_url.fragment or not re.fullmatch(rb"/[A-Za-z0-9][A-Za-z0-9.-]{0,62}", bucket)):
        raise ReadbackRefused
    target = staging_bucket_url.copy_with(raw_path=(
        bucket + b"/" + quote(archive.object_key, safe="/").encode("ascii")
        + b"?versionId=" + quote(archive.version_id, safe="").encode("ascii")
    ))
    _require_current_attempt(deadline, active)
    return _AuthenticatedReadback(storage, archive, target, deadline, sign_read, active)


@dataclass(frozen=True, slots=True)
class _AuthenticatedReadback:
    storage: httpx.AsyncClient
    archive: CommittedExport
    target: httpx.URL
    deadline: float
    sign_read: Callable[[str, str], httpx.Headers]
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
            signed = self.sign_read(str(self.target), request_range)
            if not signed.get("Authorization") or not set(signed) <= _SIGNATURE_HEADERS:
                raise ReadbackRefused
            # Only the relay controls the URL, headers that route the request, and transport settings.
            request = httpx.Request("GET", self.target, headers=[
                *signed.multi_items(), ("Range", request_range), ("Accept-Encoding", "identity"),
            ])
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
