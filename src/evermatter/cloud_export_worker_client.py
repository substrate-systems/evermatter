"""A protected export Job's calls to the protected executor (contain-cloud-controller-compromise D4).

The pause, upload and pack Pods each send their projected Kubernetes token to the executor, which checks the Pod
and the storage behind its mounts before it answers. The Pod holds no storage credential: the executor hands out
one part URL at a time and relays ciphertext ranges for the pack's readback. Every call is bounded by a deadline.
The executor answers "try again" with 429 or 503 and `Retry-After`; every other refusal is final (see
`cloud_executor_client`).
"""

from __future__ import annotations

import json
import os
import ssl
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from threading import Event

import httpx

from . import cloud_grant
from .cloud_executor_client import (
    MAX_ATTEMPTS,
    RETRY_BUDGET,
    RETRY_DELAY,
    retry_after,
    retryable,
)
from .cloud_export import EXPORT_FAILED, ExportRefused
from .cloud_export_pack import CiphertextRange, PackSeal, ReadbackVersion
from .cloud_export_protocol import (
    ADMIT,
    CA_FILE,
    CAPTURE,
    CREDENTIAL_DIR,
    EXECUTOR_URL_ENV,
    EXPORT_PATH,
    MAX_PARTS,
    PART,
    RANGE,
    SEAL,
    TOKEN_FILE,
    VERIFIED,
    VERIFY_BLOCK_BYTES,
    step_seconds,
)
from .cloud_worker_identity import TOKEN_MAX_BYTES

# The client waits this long past the executor's own limit for a call, so the executor's answer ends the call.
_CLIENT_MARGIN_SECONDS = 2
# A JSON answer carries one part URL or one seal receipt; a range answer carries one verification block.
_JSON_BYTES = 16 * 1024
_SEAL_FIELDS = frozenset({"object_key", "version", "bytes", "sha256"})


class ExportExecutor:
    """One export's calls, from one Job. `stop` is set when the Pod is told to end."""

    def __init__(self, export_id: str, *, deadline: float | None = None, stop: Event | None = None,
                 env: Mapping[str, str] | None = None, credentials: Path = Path(CREDENTIAL_DIR),
                 sleep: Callable[[float], None] | None = None) -> None:
        values = os.environ if env is None else env
        url = httpx.URL(values.get(EXECUTOR_URL_ENV, ""))
        if (url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment
                or url.raw_path != EXPORT_PATH.encode("ascii")):
            raise ExportRefused(EXPORT_FAILED)
        self._url, self._export_id, self._deadline = url, export_id, deadline
        self._credentials, self._stop = credentials, stop or Event()
        # The wake-up on `stop` lets a SIGTERM end a wait at once; a test replaces it.
        self._wait = sleep or (lambda seconds: self._stop.wait(seconds))
        # The executor's certificate is a platform-issued leaf under the projected CA, so this client trusts that CA only.
        tls = ssl.create_default_context(cafile=str(credentials / CA_FILE))
        self._client = httpx.Client(verify=tls, trust_env=False, follow_redirects=False)

    @property
    def deadline(self) -> float | None:
        """The monotonic time at which the whole Job must end, or None for a step with no overall bound."""
        return self._deadline

    def close(self) -> None:
        self._client.close()

    # -- the six steps -------------------------------------------------------------------------------------------

    def admit(self) -> None:
        self._json(ADMIT, {})

    def capture(self) -> None:
        self._json(CAPTURE, {})

    def part_url(self, number: int) -> str:
        """The URL for one part. A part URL is single-use in effect: the Pod sends the part at once."""
        if not 1 <= number <= MAX_PARTS:
            raise ExportRefused(EXPORT_FAILED)
        url = self._json(PART, {"part": number}).get("url")
        # A plain-HTTP part URL would carry the archive without TLS; the ciphertext is the only thing it protects.
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ExportRefused(EXPORT_FAILED)
        return url

    def seal(self, receipt: PackSeal) -> ReadbackVersion:
        """Report the pack's seal and wait until the executor has completed the upload and named its version."""
        fields = {"bytes": receipt.bytes, "sha256": receipt.sha256, "parts": receipt.parts}
        # The executor answers 503 until the provider lists every part, so the wait is the pack's deadline.
        document = self._json(SEAL, fields, until=self._deadline, attempts=None)
        if set(document) != _SEAL_FIELDS or not all(
                isinstance(document[name], str) for name in ("object_key", "version", "sha256")
        ) or type(document["bytes"]) is not int:
            raise ExportRefused(EXPORT_FAILED)
        return ReadbackVersion(document["object_key"], document["version"], document["bytes"], document["sha256"])

    def fetch(self, binding: ReadbackVersion, offset: int, length: int) -> CiphertextRange:
        """One block of the sealed version. The pack checks the answer against its own binding."""
        # The executor's range lanes are few: a busy answer means ask again until the pack's deadline, as a seal's wait is.
        reply = self._exchange(RANGE, {"offset": offset, "length": length}, limit=VERIFY_BLOCK_BYTES,
                               until=self._deadline, attempts=None)
        try:
            return CiphertextRange(
                reply.headers["X-Export-Version"], int(reply.headers["X-Export-Offset"]),
                int(reply.headers["X-Export-Total"]), reply.body,
            )
        except (KeyError, ValueError):
            raise ExportRefused(EXPORT_FAILED) from None

    def verified(self, version: str) -> None:
        """Say that the full readback of this version matched; the executor then publishes it."""
        self._json(VERIFIED, {"version": version})

    # -- transport -----------------------------------------------------------------------------------------------

    def _json(self, step: str, fields: dict, *, until: float | None = None, attempts: int | None = MAX_ATTEMPTS) -> dict:
        reply = self._exchange(step, fields, limit=_JSON_BYTES, until=until, attempts=attempts)
        try:
            document = json.loads(reply.body)
        except ValueError:
            raise ExportRefused(EXPORT_FAILED) from None
        if not isinstance(document, dict):
            raise ExportRefused(EXPORT_FAILED)
        return document

    def _token(self) -> str:
        # The kubelet rotates the projected token, so each call reads the file again.
        with (self._credentials / TOKEN_FILE).open("rb") as stream:
            token = stream.read(TOKEN_MAX_BYTES + 1)
        if len(token) > TOKEN_MAX_BYTES or not token.isascii() or not cloud_grant.valid_token_shape(token.decode("ascii")):
            raise ExportRefused(EXPORT_FAILED)
        return token.decode("ascii")

    def _exchange(self, step: str, fields: dict, *, limit: int, until: float | None = None,
                  attempts: int | None = MAX_ATTEMPTS) -> _Reply:
        """Send one step and return its 200 answer, asking again while the executor says to.

        `until` is the monotonic time at which to stop asking; by default a call takes the retry budget. `attempts`
        None means the wait is bounded by `until` alone, as a seal's is.
        """
        stop_at = min(
            until if until is not None else time.monotonic() + RETRY_BUDGET,
            self._deadline if self._deadline is not None else float("inf"),
        )
        attempt = 0
        while True:
            attempt += 1
            if self._stop.is_set():
                raise ExportRefused(EXPORT_FAILED)
            timeout = min(step_seconds(step) + _CLIENT_MARGIN_SECONDS, max(stop_at - time.monotonic(), 0.1))
            try:
                reply = self._send(step, fields, limit=limit, timeout=timeout)
            except (httpx.TransportError, TimeoutError):
                delay = RETRY_DELAY
            else:
                if reply.status == 200:
                    return reply
                if not retryable(reply.status):
                    raise ExportRefused(EXPORT_FAILED, {"executor_status": reply.status})
                delay = reply.delay
            if (attempts is not None and attempt >= attempts) or time.monotonic() + delay >= stop_at:
                raise ExportRefused(EXPORT_FAILED)
            self._wait(delay)

    def _send(self, step: str, fields: dict, *, limit: int, timeout: float) -> _Reply:
        body = bytearray()
        with self._client.stream(
            "POST", f"{self._url}/{step}", json={"export_id": self._export_id, **fields},
            headers={"Authorization": f"Bearer {self._token()}"}, timeout=timeout,
        ) as response:
            if response.status_code != 200:
                return _Reply(response.status_code, b"", response.headers, retry_after(response))
            for chunk in response.iter_bytes(64 * 1024):
                if len(body) + len(chunk) > limit:
                    raise ExportRefused(EXPORT_FAILED)
                body.extend(chunk)
            return _Reply(200, bytes(body), response.headers, 0.0)


class _Reply:
    """One answer: its status, its bounded body and headers, and the delay that a retry status asks for."""

    __slots__ = ("status", "body", "headers", "delay")

    def __init__(self, status: int, body: bytes, headers: httpx.Headers, delay: float) -> None:
        self.status, self.body, self.headers, self.delay = status, body, headers, delay
