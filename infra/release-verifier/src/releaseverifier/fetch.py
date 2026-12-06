"""Bounded HTTP reads. Every call has a timeout, a byte cap and a deadline for the whole read."""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

# Connect, read, write and pool waits each stop after this long (the Job's own deadline is the backstop).
REQUEST_TIMEOUT = httpx.Timeout(10.0)
# A read that keeps sending data under the per-wait timeout still stops after this long.
READ_DEADLINE_SECONDS = 30.0


class FetchError(Exception):
    """A read failed: the network, a size cap or a deadline. The caller treats the candidate as pending."""


@dataclass(frozen=True)
class Fetched:
    status: int
    headers: httpx.Headers
    body: bytes


def new_client() -> httpx.Client:
    # Redirects are followed: GitHub redirects a renamed repository, and ghcr redirects a blob to its CDN.
    # httpx drops the Authorization header on a redirect to another origin.
    return httpx.Client(timeout=REQUEST_TIMEOUT, follow_redirects=True, max_redirects=5)


def fetch(
    client: httpx.Client,
    url: str,
    *,
    cap: int,
    method: str = "GET",
    headers: dict[str, str] | None = None,
) -> Fetched:
    started = time.monotonic()
    try:
        with client.stream(method, url, headers=headers) as response:
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > cap:
                    raise FetchError(f"{method} {url} sent more than {cap} bytes")
                if time.monotonic() - started > READ_DEADLINE_SECONDS:
                    raise FetchError(f"{method} {url} took more than {READ_DEADLINE_SECONDS:.0f} s")
            return Fetched(response.status_code, response.headers, bytes(body))
    except httpx.HTTPError as error:
        raise FetchError(f"{method} {url}: {error}") from error
