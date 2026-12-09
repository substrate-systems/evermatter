"""A certificate that cert-manager rewrites is served on the next handshake, with no restart."""

import asyncio
import datetime
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from evermatter.cloud_service_tls import reload_when_rewritten, server_context

HOST = "service.example.test"


def _write_certificate(directory: Path, subject: str) -> bytes:
    """A new self-signed certificate and key at `tls.crt` and `tls.key`. Returns the certificate's DER bytes.

    Each certificate needs its own subject. Before Python 3.13 the default client context does not allow partial-chain
    verification, so OpenSSL looks a self-signed issuer up by subject in the trust store and takes the first match;
    two certificates with one subject then fail to verify."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    (directory / "tls.key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (directory / "tls.crt").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    return certificate.public_bytes(serialization.Encoding.DER)


async def _served_certificate(port: int, trusted: Path) -> bytes:
    client = ssl.create_default_context(cafile=trusted)
    _reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client, server_hostname=HOST)
    try:
        return writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
    finally:
        writer.close()
        await writer.wait_closed()


def test_a_rewritten_certificate_file_is_served_on_the_next_handshake(tmp_path: Path) -> None:
    first = _write_certificate(tmp_path, "first")
    first_pem = (tmp_path / "tls.crt").read_bytes()
    paths = (tmp_path / "tls.crt", tmp_path / "tls.key")
    context = server_context(*paths)

    async def run() -> tuple[bytes, bytes]:
        server = await asyncio.start_server(lambda _r, _w: None, "127.0.0.1", 0, ssl=context)
        port = server.sockets[0].getsockname()[1]
        watcher = asyncio.create_task(reload_when_rewritten(paths, lambda: context.load_cert_chain(*paths), interval=0.02))
        try:
            second = _write_certificate(tmp_path, "second")
            # The client trusts both certificates, so only the one the server presents can differ.
            trusted = tmp_path / "trusted.pem"
            trusted.write_bytes(first_pem + (tmp_path / "tls.crt").read_bytes())
            async with asyncio.timeout(5):
                while (served := await _served_certificate(port, trusted)) != second:
                    await asyncio.sleep(0.02)
            return served, second
        finally:
            watcher.cancel()
            server.close()

    served, second = asyncio.run(run())

    assert served == second
    assert served != first
