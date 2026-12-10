"""Read exact ciphertext ranges for one authenticated protected pack worker."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from .cloud_export_protocol import SIGNATURE_HEADERS, VERIFY_BLOCK_BYTES


@dataclass(frozen=True, slots=True)
class CommittedExport:
    object_key: str
    version_id: str
    ciphertext_bytes: int


class ReadbackRefused(Exception):
    """The request or response differs from the committed ciphertext range.

    Its message is a fixed short phrase that names the failed check, for the executor's log. It carries
    only a status code or a header name, never a URL, a header value, a signature or a key.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)


class ReadbackUnavailable(Exception):
    """The protected storage read did not return usable evidence in time."""


def _require_current_attempt(deadline: float, active: Callable[[], bool]) -> None:
    if not active():
        raise ReadbackRefused("attempt no longer active")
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
    if not archive.version_id or archive.version_id == "null":
        raise ReadbackRefused("committed version id is missing or null")
    if type(archive.ciphertext_bytes) is not int or archive.ciphertext_bytes <= 0:
        raise ReadbackRefused("committed ciphertext size is not positive")
    if any(part in ("", ".", "..") for part in archive.object_key.split("/")):
        raise ReadbackRefused("committed object key is not a plain path")
    # The existing staging client uses path-style requests with one bucket segment.
    bucket = staging_bucket_url.raw_path.removesuffix(b"/")
    if (staging_bucket_url.scheme != "https" or not staging_bucket_url.host or staging_bucket_url.userinfo
            or staging_bucket_url.fragment or not re.fullmatch(rb"/[A-Za-z0-9][A-Za-z0-9.-]{0,62}", bucket)):
        raise ReadbackRefused(
            "staging url is not https" if staging_bucket_url.scheme != "https" else "staging url is not a plain bucket url")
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

    def _response_difference(self, response: httpx.Response, content_range: str, length: int) -> str | None:
        """The first check that the storage's answer fails, as a fixed phrase: a status code or a header name."""
        if response.status_code != 206:
            return f"response status {response.status_code}"
        headers = response.headers
        if headers.get("X-Amz-Version-Id") != self.archive.version_id:
            return "response header X-Amz-Version-Id differs"
        if headers.get("Content-Range") != content_range:
            return "response header Content-Range differs"
        if headers.get("Content-Length") != str(length):
            return "response header Content-Length differs"
        if headers.get("Content-Encoding", "identity").lower() != "identity":
            return "response header Content-Encoding differs"
        return None

    async def read(self, offset: int, length: int) -> bytes:
        if type(offset) is not int:
            raise ReadbackRefused("range offset is not an integer")
        if type(length) is not int:
            raise ReadbackRefused("range length is not an integer")
        if not 1 <= length <= VERIFY_BLOCK_BYTES:
            raise ReadbackRefused("range length is out of bounds")
        if not 0 <= offset <= self.archive.ciphertext_bytes - length:
            raise ReadbackRefused("range offset is outside the object")
        _require_current_attempt(self.deadline, self.active)
        last = offset + length - 1
        request_range = f"bytes={offset}-{last}"
        content_range = f"bytes {offset}-{last}/{self.archive.ciphertext_bytes}"
        try:
            signed = self.sign_read(str(self.target), request_range)
            if not signed.get("Authorization") or not set(signed) <= SIGNATURE_HEADERS:
                raise ReadbackRefused("signer returned unexpected headers")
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
                differs = self._response_difference(response, content_range, length)
                if differs:
                    raise ReadbackRefused(differs)
                async for chunk in response.aiter_raw(chunk_size=64 * 1024):
                    if len(body) + len(chunk) > length:
                        raise ReadbackRefused("response body is longer than the range")
                    body.extend(chunk)
        except (TimeoutError, httpx.HTTPError, ValueError):
            # Keep provider URLs and authentication headers out of diagnostics.
            raise ReadbackUnavailable from None
        if len(body) != length:
            raise ReadbackUnavailable
        data = bytes(body)
        _require_current_attempt(self.deadline, self.active)
        return data
