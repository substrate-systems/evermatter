"""A protected export worker's calls to the protected executor under the shared retry contract (D4).

The client's projected credential files are fixtures — the CA only has to parse for the client's TLS context, and
the token only has to keep its compact shape — and the executor is a mock transport that answers "busy" until its
range lane frees, as the real route does.
"""

from __future__ import annotations

import datetime
import time
from pathlib import Path

import httpx
import jwt
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

from evermatter.cloud_executor_client import MAX_ATTEMPTS
from evermatter.cloud_export_pack import ReadbackVersion
from evermatter.cloud_export_protocol import CA_FILE, EXECUTOR_URL_ENV, EXPORT_PATH, TOKEN_FILE
from evermatter.cloud_export_worker_client import ExportExecutor

EXECUTOR_URL = f"https://executor.example.test{EXPORT_PATH}"
BINDING = ReadbackVersion("exports/cell/export.age", "version-1", 8, "ab" * 32)


def _credentials(directory: Path) -> Path:
    """The projected credential volume as the kubelet would lay it down: a CA file and the worker token."""
    key = Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "executor.example.test")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
                   .not_valid_after(now + datetime.timedelta(hours=1))
                   .sign(key, algorithm=None))
    directory.mkdir(parents=True)
    (directory / CA_FILE).write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (directory / TOKEN_FILE).write_text(
        jwt.encode({"pod": "x", "name": "export-pod"}, "fixture-only-secret-for-the-worker-token", algorithm="HS256"),
        encoding="ascii")
    return directory


def _executor(tmp_path: Path, handler, **kwargs) -> ExportExecutor:
    executor = ExportExecutor(
        "export-id", env={EXECUTOR_URL_ENV: EXECUTOR_URL}, credentials=_credentials(tmp_path / "credentials"),
        sleep=lambda _: None, **kwargs,
    )
    executor._client = httpx.Client(transport=httpx.MockTransport(handler))
    return executor


def test_a_busy_range_lane_keeps_the_read_waiting_until_the_pack_deadline(tmp_path: Path) -> None:
    """Defect: the pack's read failed its export while the executor's range slots stayed full past MAX_ATTEMPTS
    busy answers, although a "busy" answer asks only for a later retry."""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) <= MAX_ATTEMPTS + 2:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"code": "EXPORT_EXECUTOR_BUSY"})
        return httpx.Response(200, content=b"\x07" * 4, headers={
            "X-Export-Version": BINDING.version, "X-Export-Offset": "0", "X-Export-Total": str(BINDING.bytes),
        })

    executor = _executor(tmp_path, handler, deadline=time.monotonic() + 60)

    block = executor.fetch(BINDING, 0, 4)

    assert len(calls) == MAX_ATTEMPTS + 3
    assert (block.version, block.offset, block.total, block.data) == (BINDING.version, 0, BINDING.bytes, b"\x07" * 4)
