"""The deployed executor serves the export steps when staging is set.

The export suite builds `ProtectedExports`' routes itself, so nothing else proves `serve` mounts them on the
listener: if the routes existed but the deployed service never added them, each step's path would answer 404.
This drives `serve` against the real cell database and asks the app it hands the listener for each step; every
one answers the bearer-token refusal that precedes every other check.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID
from evermatter import cloud_executor_service as service
from evermatter.cloud_export_protocol import (
    ADMIT,
    CAPTURE,
    EXPORT_PATH,
    PART,
    RANGE,
    SEAL,
    VERIFIED,
)

SECRET = "s" * 40
STEPS = (ADMIT, CAPTURE, PART, SEAL, RANGE, VERIFIED)


def _self_signed(directory: Path) -> None:
    """One throwaway certificate: the listener's files, and the cluster CA stand-in."""
    key = Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "executor.example.test")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC) - timedelta(days=1))
        .not_valid_after(datetime.now(UTC) + timedelta(days=1))
        .sign(key, algorithm=None)
    )
    (directory / "tls.crt").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (directory / "tls.key").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )


async def test_the_deployed_executor_answers_every_export_step(cell_db, tmp_path, monkeypatch) -> None:
    tls_dir, account_dir = tmp_path / "tls", tmp_path / "serviceaccount"
    tls_dir.mkdir(), account_dir.mkdir()
    _self_signed(tls_dir)
    # The cluster CA only has to load; the Pod token is never read because each request is refused
    # before any TokenReview.
    (account_dir / "ca.crt").write_bytes((tls_dir / "tls.crt").read_bytes())
    (account_dir / "token").write_text("executor-service-account", encoding="ascii")

    served = {}

    def listener(app, _context, *, port, concurrency):
        served["app"] = app

        class Served:
            async def serve(self) -> None:  # the test calls the app itself instead of binding a port
                pass

        return Served()

    monkeypatch.setattr(service, "SERVICE_ACCOUNT_DIR", account_dir)
    monkeypatch.setattr(service, "server", listener)
    monkeypatch.setattr(service.prometheus_client, "start_http_server", lambda *args, **kwargs: None)

    config = service.ExecutorConfig.from_env(
        {
            service.URL_ENV: "https://executor.example.test:8770",
            service.DATABASE_DSN_ENV: cell_db.dsn(role="exomem_executor"),
            service.SUBSTRATE_ORIGIN_ENV: "https://substrate.example.test",
            service.SECRET_ENV: SECRET,
            service.cloud_grant.GRANT_PUBLIC_KEY_ENV: (
                Ed25519PrivateKey.generate()
                .public_key()
                .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
                .decode()
            ),
            service.NAMESPACE_PREFIX_ENV: "exo-cell-",
            service.TLS_DIR_ENV: str(tls_dir),
            service.STAGING_ENDPOINT_ENV: "https://staging.example.test",
            service.STAGING_BUCKET_ENV: "export-bucket",
            service.STAGING_KEY_ID_ENV: "staging-key-id",
            service.STAGING_KEY_ENV: "staging-application-key",
            service.EXPORT_TTL_ENV: "24",
            "KUBERNETES_SERVICE_HOST": "10.43.0.1",
            "KUBERNETES_SERVICE_PORT": "443",
        }
    )

    await service.serve(config)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=served["app"]), base_url="https://executor.example.test"
    ) as client:
        for step in STEPS:
            response = await client.post(f"{EXPORT_PATH}/{step}", json={})
            assert response.status_code == 401, (step, response.status_code)
            assert response.json() == {"code": "EXPORT_EXECUTOR_REFUSED"}
        assert (await client.post(f"{EXPORT_PATH}/detach", json={})).status_code == 404
        assert (await client.get("/healthz")).status_code == 200
