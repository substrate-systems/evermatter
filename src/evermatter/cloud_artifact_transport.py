"""Confined Cloud artifact staging through the gateway-authorized broker."""

from __future__ import annotations

import base64
import binascii
import hashlib
import http.client
import ipaddress
import json
import os
import re
import select
import socket
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import jwt

from . import client_artifacts as artifacts
from . import wire_headers

FETCH_PATH = "/internal/artifacts/fetch/v1"
BROKER_PORT = 8767
#: The broker's saturation counters. A separate port from `BROKER_PORT`, which every cell reaches for its grants:
#: the network policy admits this one from cellctl alone, so a cell cannot read fleet-wide counters.
BROKER_METRICS_PORT = 8771
# Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
GRANT_AUDIENCE = "exomem-artifact-broker"
MAX_GRANT_CHARS = 8192
GRANT_HEADER = "x-exomem-artifact-grant"
#: The tool that a grant covers, by artifact lane. The gateway signs the called tool's name into the grant's `op`.
GRANT_OPERATIONS = {"source": "save_source", "evidence": "save_evidence"}
#: The grant for a link fetch (`link-acquisition`). It is its own constant, not a `GRANT_OPERATIONS` entry: that table
#: names the artifact lanes whose grants carry file handles, and a file grant must never be valid for a link fetch.
ACQUIRE_OPERATION = "acquire"
ACQUIRE_PATH = "/internal/artifacts/acquire/v1"
#: The biggest transfer an `acquire` grant allows: the adoption ceiling. File grants keep `artifacts.MAX_FILE_BYTES`.
ACQUIRE_MAX_BYTES = 200 * 1024 * 1024
#: How long an `acquire` grant lives after it is issued; the broker checks it only when it starts the fetch.
ACQUIRE_WINDOW_SECONDS = 15 * 60
#: The grant for one read of a public page (`public-page-reads`). It is no tool name either. It names the account by a
#: digest, and not the read: the cell puts a handle back before it asks.
READ_PAGE_OPERATION = "read_page"
READ_PAGE_PATH = "/internal/artifacts/read-page/v1"
READ_PAGE_WINDOW_SECONDS = 2 * 60
#: The cell waits this long for the broker's answer. The broker needs at most 55 s: 10 to send and 45 for the reply.
_READ_PAGE_SECONDS = 75
#: A kept page does not wait longer than this to say how many reads were used.
_PAGE_USAGE_SECONDS = 3
#: The broker returns each origin header that `client_artifacts.SIGNAL_HEADERS` names, and the origin status, under this prefix.
ORIGIN_HEADER_PREFIX = "x-exomem-origin-"
ORIGIN_STATUS_HEADER = ORIGIN_HEADER_PREFIX + "status"
#: The final address a link fetch ended on, so the cell's row and verdict pick the same one the broker applied.
ORIGIN_URL_HEADER = ORIGIN_HEADER_PREFIX + "url"
#: A failure body names the closed cause (`client_artifacts.CAUSES`) in this key.
CAUSE_KEY = "cause"
MAX_FILENAME_BYTES = 1024
_MIME_TOKEN = r"[A-Za-z0-9!#$&^_.+\-]+"
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def _failure() -> artifacts.SafeFetchError:
    return artifacts.SafeFetchError("SAFE_FETCH_FAILED", "artifact broker transport is unavailable")


def artifact_head_headers(staged: artifacts.StagedArtifact) -> list[tuple[bytes, bytes]]:
    """The head a broker writes for one staged artifact, on both the file-fetch and the link-acquisition paths."""
    return wire_headers.write_pairs([
        (b"content-length", str(staged.size).encode("ascii")),
        (b"content-type", transport_content_type(staged.content_type).encode("ascii")),
        (b"x-exomem-artifact-sha256", staged.sha256.encode("ascii")),
        (b"x-exomem-artifact-filename", encode_filename(staged.filename).encode("ascii")),
    ])


def read_artifact_head(response: http.client.HTTPResponse) -> tuple[int, str, str, str | None]:
    """The (size, sha256, mime, filename) of a staged artifact's response head, or raise the transport failure.

    The artifact headers read through `wire_headers`: a broker that already emits the renamed
    `x-evermatter-*` spellings must parse the same as one that emits the legacy ones.
    """
    length = response.getheader("Content-Length")
    if not isinstance(length, str) or re.fullmatch(r"[0-9]{1,10}", length) is None:
        raise _failure()
    size = int(length)
    expected = wire_headers.read(response.getheader, "X-Exomem-Artifact-SHA256")
    if not isinstance(expected, str) or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
        raise _failure()
    declared_mime = response.getheader("Content-Type")
    if not isinstance(declared_mime, str) or not declared_mime:
        raise _failure()
    mime = transport_content_type(declared_mime)
    filename = decode_filename(wire_headers.read(response.getheader, "X-Exomem-Artifact-Filename"))
    return size, expected, mime, filename


def descriptor_digest(file: Mapping[str, object]) -> str:
    """Bind the canonical file ID and otherwise exact descriptor values."""
    file_id = artifacts._file_id(file)
    url = file.get("download_url")
    if not isinstance(url, str) or not url or len(url) > 8192:
        raise _failure()
    mime, filename = file.get("mime_type"), file.get("file_name")
    if mime is not None and (not isinstance(mime, str) or len(mime) > 255):
        raise _failure()
    if filename is not None and (
        not isinstance(filename, str) or len(filename.encode("utf-8")) > MAX_FILENAME_BYTES
    ):
        raise _failure()
    try:
        raw = json.dumps(
            [file_id, url, mime, filename], ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    except (UnicodeError, TypeError, ValueError) as error:
        raise _failure() from error
    return hashlib.sha256(raw).hexdigest()


def transport_content_type(value: object) -> str:
    """Validate MIME metadata before it becomes an HTTP response header."""
    mime = artifacts._content_type(value) or "application/octet-stream"
    if re.fullmatch(f"{_MIME_TOKEN}/{_MIME_TOKEN}", mime) is None:
        raise _failure()
    return mime


def encode_filename(value: str) -> str:
    from .preserve import _sanitize_filename

    filename = _sanitize_filename(value)
    try:
        encoded = filename.encode("utf-8")
    except UnicodeError as error:
        raise _failure() from error
    if (
        not encoded
        or len(encoded) > MAX_FILENAME_BYTES
        or any(ord(char) < 32 or ord(char) == 127 for char in filename)
    ):
        raise _failure()
    return base64.urlsafe_b64encode(encoded).decode("ascii").rstrip("=")


def decode_filename(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 4 * ((MAX_FILENAME_BYTES + 2) // 3):
        raise _failure()
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        filename = raw.decode("utf-8")
    except (UnicodeError, ValueError, binascii.Error) as error:
        raise _failure() from error
    if encode_filename(filename) != value.rstrip("="):
        raise _failure()
    return filename


def broker_endpoint(value: str) -> tuple[str, int]:
    try:
        parsed = urlsplit(value)
        address = ipaddress.IPv4Address(parsed.hostname or "")
        port = parsed.port
    except (ValueError, TypeError) as error:
        raise _failure() from error
    if (
        parsed.scheme != "http"
        or port != BROKER_PORT
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
        or not any(address in network for network in _PRIVATE_NETWORKS)
    ):
        raise _failure()
    return str(address), port


class _PrivateConnection(http.client.HTTPConnection):
    """Connect to the literal broker address without involving cell DNS."""

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        try:
            self.sock.connect((self.host, self.port))
        except BaseException:
            self.sock.close()
            raise


def _is_this_cell(cell: str) -> bool:
    """Whether the request's access token comes from the Cloud gateway for this cell."""
    from fastmcp.server import dependencies

    token = dependencies.get_access_token()
    # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
    return (
        token is not None
        and token.claims.get("iss") == "exomem-cloud-cell"
        and token.claims.get("sub") == cell
        and bool(cell)
    )


def _request_grant(file: Mapping[str, object], *, cell: str, operation: str, index: int) -> str:
    from fastmcp.server import dependencies

    if not _is_this_cell(cell):
        raise _failure()
    # Accepted under the `x-evermatter-` spelling too; writers flip in a later release.
    grant = wire_headers.read(dependencies.get_http_headers().get, GRANT_HEADER)
    if not isinstance(grant, str) or not grant or len(grant) > MAX_GRANT_CHARS:
        raise _failure()
    try:
        # The broker verifies the signature. Here the authenticated private
        # request must match the local cell and the caller's artifact lane.
        claims = jwt.decode(grant, options={"verify_signature": False})
        handles = claims.get("handles")
        if (
            claims.get("sub") != cell
            or claims.get("op") != operation
            or not isinstance(handles, list)
            or type(index) is not int
            or not 0 <= index < len(handles)
            or handles[index] != descriptor_digest(file)
        ):
            raise _failure()
    except (jwt.PyJWTError, TypeError, ValueError, UnicodeError) as error:
        raise _failure() from error
    return grant


def _read_body(
    connection: http.client.HTTPConnection,
    response: http.client.HTTPResponse,
    *,
    size: int,
    budget: artifacts.FetchBudget,
    deadline: float,
    cancel: Callable[[], None],
    output,
    stop: threading.Event | None = None,
) -> str:
    """Stream exactly `size` bytes of the broker's response into `output`; return their SHA-256 in hex.

    Each read waits at most the stall limit, and the deadline moves later with the bytes received when the budget has a
    minimum rate (a link fetch), so a slow but live transfer finishes and a stalled one does not.
    """
    digest, written = hashlib.sha256(), 0
    while True:
        if stop is not None and stop.is_set():
            raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "download retrieval cancelled")
        limit = budget.extended(deadline, written)
        if connection.sock is not None:
            connection.sock.settimeout(artifacts.remaining_retrieval_timeout(limit))
        block = artifacts._bounded_retrieval_call(
            partial(response.read, artifacts._CHUNK_SIZE), deadline=limit, cancel=cancel
        )
        artifacts.remaining_retrieval_timeout(limit)
        if not block:
            break
        written += len(block)
        budget.validate_content_length(written)
        if written > size:
            raise _failure()
        digest.update(block)
        output.write(block)
    if written != size:
        raise _failure()
    return digest.hexdigest()


def stage_cloud_artifact(
    file: Mapping[str, object],
    budget: artifacts.FetchBudget,
    *,
    index: int,
    lane: str | None,
    batch_deadline: float | None = None,
) -> artifacts.StagedArtifact:
    endpoint = broker_endpoint(os.environ.get("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL", ""))
    operation = GRANT_OPERATIONS.get(lane)
    if operation is None:
        raise _failure()
    cell = os.environ.get("EVERMATTER_CLOUD_CELL_ID", "")
    grant = _request_grant(file, cell=cell, operation=operation, index=index)
    body = json.dumps(
        {
            "file": {
                key: file.get(key) for key in ("file_id", "download_url", "mime_type", "file_name")
            },
            "index": index,
            "cell": cell,
            "operation": operation,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    deadline = min(
        artifacts._monotonic() + artifacts._RETRIEVAL_DEADLINE_SECONDS,
        batch_deadline or float("inf"),
    )
    connection = _PrivateConnection(
        *endpoint, timeout=artifacts.remaining_retrieval_timeout(deadline)
    )
    response = None
    destination = None
    cancel = partial(artifacts._cancel_connection, connection)
    try:
        artifacts._bounded_retrieval_call(
            partial(
                connection.request,
                "POST",
                FETCH_PATH,
                body=body,
                headers={
                    "Authorization": f"Bearer {grant}",
                    "Content-Type": "application/json",
                    "Accept-Encoding": "identity",
                },
            ),
            deadline=deadline,
            cancel=cancel,
        )
        response = artifacts._bounded_retrieval_call(
            connection.getresponse, deadline=deadline, cancel=cancel
        )
        if response.status != 200:
            raise _failure()
        size, expected, mime, filename = read_artifact_head(response)
        budget.validate_content_length(size)
        fd, raw_path = tempfile.mkstemp(prefix="exomem-artifact-")
        destination = Path(raw_path)
        with os.fdopen(fd, "wb") as output:
            actual = _read_body(
                connection, response, size=size, budget=budget, deadline=deadline, cancel=cancel, output=output
            )
        if actual != expected:
            raise _failure()
        budget.consume(size)
        return artifacts.StagedArtifact(
            artifacts._file_id(file), destination, size, expected, mime, filename
        )
    except BaseException as error:
        if destination is not None:
            destination.unlink(missing_ok=True)
        cancel()
        if isinstance(error, (OSError, http.client.HTTPException, ValueError, UnicodeError)):
            raise _failure() from error
        raise
    finally:
        if response is not None:
            response.close()
        connection.close()


# --- A link fetch (`link-acquisition`) ------------------------------------------------------------------------


def url_digest(url: str) -> str:
    """The lowercase hex SHA-256 of the exact URL string's UTF-8 bytes, as the gateway signs it into an `acquire` grant."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def acquire_grant(url: str) -> str | None:
    """The `acquire` grant that the gateway signed for this call and this exact address; None when it signed none."""
    return _call_grant(ACQUIRE_OPERATION, url)


def _call_grant(operation: str, url: str | None = None) -> str | None:
    """The grant that the gateway signed for this call; None when it signed none for `operation` or for `url`.

    None covers a gateway that does not sign the operation yet, so a newer cell refuses with a next step instead of
    failing at the broker. The broker verifies the signature; here the grant must only be this cell's and this address's.
    """
    from fastmcp.server import dependencies

    cell = os.environ.get("EVERMATTER_CLOUD_CELL_ID", "")
    if not _is_this_cell(cell):
        return None
    grant = wire_headers.read(dependencies.get_http_headers().get, GRANT_HEADER)
    if not isinstance(grant, str) or not grant:
        return None
    try:
        claims = jwt.decode(grant, options={"verify_signature": False})
        matches = claims.get("op") == operation and claims.get("sub") == cell
        if url is not None:
            matches = matches and claims.get("url_sha256") == url_digest(url)
    except (jwt.PyJWTError, TypeError, ValueError, UnicodeError):
        return None
    return grant if matches else None


def _await_head(connection: http.client.HTTPConnection, *, deadline: float, stop: threading.Event) -> None:
    """Wait for the broker's response head, which can take until the grant's window ends.

    The broker holds a request for a pool slot, so the wait is far longer than the stall limit of one read. Waiting on
    the socket keeps the wait interruptible, which a blocking `getresponse` is not.
    """
    while connection.sock is not None:
        if stop.is_set():
            raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "download retrieval cancelled")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "download retrieval timed out", cause="timeout")
        readable, _, _ = select.select([connection.sock], [], [], min(1.0, remaining))
        if readable:
            return


def _origin_headers(response: http.client.HTTPResponse) -> dict[str, str]:
    """The origin's headers that the broker passes through, by their origin names."""
    found = {}
    for name in artifacts.SIGNAL_HEADERS:
        value = wire_headers.read(response.getheader, ORIGIN_HEADER_PREFIX + name)
        if value is not None:
            found[name] = value[:512]
    return found


def _origin_header(response: http.client.HTTPResponse, name: str) -> str | None:
    """One origin header of the response head, under either of its two spellings."""
    return wire_headers.read(response.getheader, ORIGIN_HEADER_PREFIX + name)


def _acquire_failure(response: http.client.HTTPResponse, origin: Mapping[str, str]) -> artifacts.SafeFetchError:
    """The fetcher error that the broker's failure answer stands for: its closed cause, and the origin's status and headers."""
    cause = None
    try:
        value = json.loads(response.read(4096)).get(CAUSE_KEY)
        cause = value if value in artifacts.CAUSES else None
    except (ValueError, AttributeError, OSError, http.client.HTTPException):
        pass
    status = _origin_header(response, "status")
    return artifacts.SafeFetchError(
        "SAFE_FETCH_FAILED", "the artifact broker could not fetch the link", cause=cause,
        status=int(status) if status is not None and status.isascii() and status.isdigit() else None, headers=origin,
    )


def stage_cloud_acquisition(
    url: str,
    *,
    grant: str,
    max_bytes: int,
    scratch: Path,
    gate: Callable[[artifacts.FetchResponse], int | None],
    stop: threading.Event,
    setting: Mapping[str, object] | None = None,
) -> artifacts.StagedArtifact:
    """Fetch a link through the broker under one `acquire` grant, and stage the bytes in `scratch`.

    The grant is presented once: the broker makes the site-policy reads and the narrow retries inside that use.
    `setting` is the cell's own link-acquisition setting, so the broker stops before the body of a row the cell
    will not keep. `gate` sees the final address, the origin's status and its allow-listed headers before a body
    byte is read, as it does for a direct fetch — and it takes the cell's lane there.
    """
    endpoint = broker_endpoint(os.environ.get("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL", ""))
    cell = os.environ.get("EVERMATTER_CLOUD_CELL_ID", "")
    try:
        window = float(jwt.decode(grant, options={"verify_signature": False})["exp"]) - time.time()
    except (jwt.PyJWTError, KeyError, TypeError, ValueError) as error:
        raise _failure() from error
    if window <= 0:
        # The grant's window ended while the job waited for its lane; the broker would refuse it.
        raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "the grant's window ended", cause="busy")
    request = {"url": url, "cell": cell, "max_bytes": max_bytes}
    if setting is not None:
        request["setting"] = setting
    body = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    budget = artifacts.FetchBudget(
        max_file_bytes=max_bytes, max_total_bytes=ACQUIRE_MAX_BYTES, min_bytes_per_second=artifacts.MIN_BYTES_PER_SECOND)
    connection = _PrivateConnection(*endpoint, timeout=artifacts._TIMEOUT_SECONDS)
    response = None
    destination = None
    cancel = partial(artifacts._cancel_connection, connection)
    try:
        connection.request(
            "POST", ACQUIRE_PATH, body=body,
            headers={"Authorization": f"Bearer {grant}", "Content-Type": "application/json", "Accept-Encoding": "identity"},
        )
        # A margin past the window: the broker answers `busy` itself at the window's end, and that answer must arrive.
        _await_head(connection, deadline=time.monotonic() + window + artifacts._TIMEOUT_SECONDS, stop=stop)
        if connection.sock is not None:
            connection.sock.settimeout(artifacts._TIMEOUT_SECONDS)
        response = connection.getresponse()
        origin = _origin_headers(response)
        if response.status != 200:
            raise _acquire_failure(response, origin)
        size, expected, mime, filename = read_artifact_head(response)
        final_url = _origin_header(response, "url")
        status = _origin_header(response, "status")
        cap = gate(artifacts.FetchResponse(
            final_url if isinstance(final_url, str) and final_url else url,
            int(status) if status is not None and status.isdigit() else 200,
            {**origin, "content-type": mime, "content-length": str(size)}, 0))
        if cap is not None:
            budget.max_file_bytes = min(budget.max_file_bytes, cap)
        budget.validate_content_length(size)
        fd, raw_path = tempfile.mkstemp(prefix="exomem-artifact-", dir=scratch)
        destination = Path(raw_path)
        with os.fdopen(fd, "wb") as output:
            actual = _read_body(
                connection, response, size=size, budget=budget,
                deadline=artifacts._monotonic() + artifacts._RETRIEVAL_DEADLINE_SECONDS, cancel=cancel, output=output,
                stop=stop)
        if actual != expected:
            raise _failure()
        return artifacts.StagedArtifact("link", destination, size, expected, mime, filename)
    except BaseException as error:
        if destination is not None:
            destination.unlink(missing_ok=True)
        cancel()
        if isinstance(error, (OSError, http.client.HTTPException, ValueError, UnicodeError)):
            raise _failure() from error
        raise
    finally:
        if response is not None:
            response.close()
        connection.close()


# --- A read of a public page (`public-page-reads`) ------------------------------------------------------------


def reads_pages() -> bool:
    """Whether this cell's deployment lets it ask the broker for public pages."""
    return bool(os.environ.get("EVERMATTER_CLOUD_PAGE_READS") == "1" and os.environ.get("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL"))


def read_page(read: str, options: Mapping[str, str]) -> dict[str, object]:
    """Ask the broker for one read under this call's grant, and return its `public_pages.answer`."""
    return _page_request({"read": read, "options": options}, _READ_PAGE_SECONDS)


def page_usage() -> tuple[int, int] | None:
    """The reads that this call's account used this month, and its allowance. None when the broker does not say."""
    answer = _page_request({}, _PAGE_USAGE_SECONDS)
    return None if "refused" in answer else (answer["used"], answer["allowance"])


def _page_request(asked: Mapping[str, object], seconds: float) -> dict[str, object]:
    from .page_read_spending import REFUSALS

    grant = _call_grant(READ_PAGE_OPERATION)
    if grant is None:
        return {"refused": "Reading public pages is not available here."}
    connection = _PrivateConnection(
        *broker_endpoint(os.environ.get("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL", "")), timeout=min(seconds, artifacts._TIMEOUT_SECONDS))
    failed = "unreachable"
    try:
        connection.connect()
        connection.sock.settimeout(seconds)
        # From here the broker can have the request, so a broken answer may stand for a read that counts.
        failed = "broken_off"
        connection.request(
            "POST", READ_PAGE_PATH, body=json.dumps(asked).encode("ascii"),
            headers={"Authorization": f"Bearer {grant}", "Content-Type": "application/json", "Accept-Encoding": "identity"},
        )
        response = connection.getresponse()
        body = response.read()
        if response.status == 200:
            return json.loads(body)
        # The broker answers so before it reads for the call: it restarted, it is busy, or it refuses the grant. A fault
        # of its own, 500, can also come after the read.
        failed = "broken_off" if response.status == 500 else "unreachable"
    except (OSError, http.client.HTTPException, ValueError):
        pass
    finally:
        connection.close()
    return {"refused": REFUSALS[failed]}
