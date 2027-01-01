"""One request to a connected provider's documented API (`connected-sources`), through the shared fetch guards.

The URL check, the public-address resolution and the pinned TLS connection are `client_artifacts`' own, so a provider
request meets the same hostile-network rules as a fetched link. Unlike the link fetcher it sends a JSON body when asked,
keeps the bounded answer in memory, follows no redirect and reaches only the host and port of its row: the row is the
policy for an API, so no site-policy file is read.
"""

from __future__ import annotations

import http.client
import json
import math
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any

from . import acquisition_policy
from . import client_artifacts as artifacts

#: The longest a provider may take to answer one request.
TIMEOUT_SECONDS = 20.0
#: Requests and address lookups at one time, apart from those of the file and link fetches: a provider that hangs
#: holds up no attachment.
WORKERS = threading.BoundedSemaphore(8)
LOOKUPS = threading.BoundedSemaphore(8)


@dataclass(frozen=True, slots=True)
class Answer:
    status: int
    body: bytes
    #: Seconds the provider asks the caller to wait (`Retry-After`, else the row's own wait header), or None.
    wait_seconds: int | None


#: The longest wait a provider's answer can ask for; a larger value is read as this, so a reply never carries an absurd one.
MAX_WAIT_SECONDS = 3600


def _wait(headers: Mapping[str, str], wait_header: str) -> int | None:
    for name in ("retry-after", wait_header.lower()):
        value = headers.get(name) if name else None
        if value is None:
            continue
        try:
            seconds = float(value.strip())
        except ValueError:
            continue
        if math.isfinite(seconds) and seconds >= 0:
            return max(1, min(MAX_WAIT_SECONDS, math.ceil(seconds)))
    return None


def send(
    url: str,
    *,
    host: str,
    port: int,
    max_bytes: int,
    json_body: Any = None,
    wait_header: str = "",
    timeout: float = TIMEOUT_SECONDS,
    deadline: float | None = None,
    user_agent: str = acquisition_policy.USER_AGENT,
    workers: threading.BoundedSemaphore = WORKERS,
    lookups: threading.BoundedSemaphore = LOOKUPS,
) -> Answer:
    """Send one GET, or one POST of `json_body`, to `url` on exactly `host`:`port`, and read at most `max_bytes`.

    A `SafeFetchError` raised once the request started carries `request_sent = True`: the provider may have taken it.

    `deadline` is an absolute time on the fetcher's clock (`client_artifacts._monotonic`) that bounds the whole
    request: address lookup, connection, response headers and body. A deadline already passed sends nothing.

    A caller whose requests must hold up no other kind brings its own `workers` and `lookups`.

    Raises `client_artifacts.SafeFetchError` with a closed `cause` for a URL off the row's host, a redirect
    (`redirects`), an answer over the cap (`too_large`), time running out (`timeout`) and a network fault; any other
    status is the caller's to read.
    """
    parsed = artifacts.validate_download_url(url)
    if parsed.hostname != host or (parsed.port or 443) != port:
        raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "the address is not the provider's", cause="not_expected")
    now = artifacts._monotonic()  # noqa: SLF001 - the fetcher's own clock, so tests that move it move both
    deadline = min(now + timeout, deadline if deadline is not None else math.inf)
    remaining = artifacts.remaining_retrieval_timeout(deadline)
    address = artifacts.resolve_public_addresses(host, port, deadline=deadline, slots=lookups)[0]
    connection = artifacts._PinnedHTTPSConnection(  # noqa: SLF001 - the shared pinned connection, not a second copy
        address, port, server_hostname=host, timeout=remaining)
    cancel = partial(artifacts._cancel_connection, connection)  # noqa: SLF001 - the fetcher's own interrupt

    def bounded(operation: Any) -> Any:
        # A socket timeout bounds each read, not the whole body; the bounded call holds one deadline across all of it.
        return artifacts._bounded_retrieval_call(  # noqa: SLF001
            operation, deadline=deadline, cancel=cancel, slots=workers)
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    headers = {
        "Host": parsed.netloc.rsplit("@", 1)[-1],
        "User-Agent": user_agent,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    body = None
    if json_body is not None:
        # ASCII escapes keep a lone surrogate in a caller's text valid JSON instead of an encoding error.
        body = json.dumps(json_body, separators=(",", ":")).encode("ascii")
        headers["Content-Type"] = "application/json"
    started = False
    try:
        # Connect first, so a failure to reach the provider is known to have sent nothing.
        bounded(connection.connect)
        started = True
        bounded(lambda: connection.request("POST" if body is not None else "GET", target, body=body,
                                           headers=headers))
        response = bounded(connection.getresponse)
        names = {name.lower(): value for name, value in response.getheaders()}
        if 300 <= response.status < 400:
            raise artifacts.SafeFetchError(
                "SAFE_FETCH_FAILED", "the provider answered with a redirect", cause="redirects", status=response.status)
        data = bounded(lambda: response.read(max_bytes + 1))
        if len(data) > max_bytes:
            raise artifacts.SafeFetchError(
                "SAFE_FETCH_FAILED", "the provider's answer is larger than allowed", cause="too_large")
        return Answer(response.status, data, _wait(names, wait_header))
    except artifacts.SafeFetchError as error:
        error.request_sent = started
        raise
    except (OSError, http.client.HTTPException) as error:
        failure = artifacts.SafeFetchError(
            "SAFE_FETCH_FAILED", "the provider could not be reached", cause=artifacts._cause_of(error))  # noqa: SLF001
        failure.request_sent = started
        raise failure from error
    finally:
        connection.close()
