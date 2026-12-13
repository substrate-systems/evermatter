"""Sign the recipient from one registered serving Pod."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import ssl
import stat
import tempfile
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import cloud_cell
from .cloud_import_registration import REGISTRATION_PATH, registration_request
from .cloud_origin import SERVING_POD_UID_ENV, ImportRecipientProof
from .cloud_worker_identity import TOKEN_MAX_BYTES

REPLY_AUDIENCE = "exomem-import-recipient-response"
REGISTRATION_URL_ENV = "EVERMATTER_CLOUD_IMPORT_REGISTRATION_URL"
_CREDENTIAL_PATH = Path("/run/exomem/import-recipient")
_KEY_PATH = Path("/run/exomem/import-reply/identity.der")
_REPLY_SECONDS = 10
_REGISTRATION_TIMEOUT = 3
_REGISTRATION_BYTES = 1024


@dataclass(frozen=True, slots=True)
class ImportReplyRegistration:
    key: Ed25519PrivateKey
    pod_uid: str
    storage_binding_id: str
    registration_id: str
    expires_at: int

    def matches(self, proof: ImportRecipientProof) -> bool:
        return (
            proof.pod_uid == self.pod_uid
            and proof.storage_binding_id == self.storage_binding_id
            and proof.registration_id == self.registration_id
            and self.expires_at > time.time()
        )

    def sign(self, proof: ImportRecipientProof, recipient: str) -> str | None:
        if not self.matches(proof):
            return None
        now = int(time.time())
        return jwt.encode({
            "aud": REPLY_AUDIENCE,
            "iat": now,
            "exp": min(now + _REPLY_SECONDS, self.expires_at),
            "import_id": proof.import_id,
            "cell_id": proof.cell_id,
            "serving_pod_uid": self.pod_uid,
            "storage_binding_id": self.storage_binding_id,
            "registration_id": self.registration_id,
            "recipient": recipient,
            "challenge": proof.challenge,
        }, self.key, algorithm="EdDSA", headers={"typ": "JWT"})


def _pod_key(path: Path) -> Ed25519PrivateKey:
    if not path.exists():
        candidate = Ed25519PrivateKey.generate()
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as pending:
            try:
                pending.write(candidate.private_bytes(
                    serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
                ))
                pending.flush()
                with suppress(FileExistsError):
                    os.link(pending.name, path)
            finally:
                os.unlink(pending.name)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid():
            raise ValueError("the serving reply key file is unsafe")
        key = serialization.load_der_private_key(stream.read(128), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("the serving reply key is not Ed25519")
    return key


class ServingImportRegistration:
    """Keep the one protected recipient registration current without blocking cell readiness."""

    def __init__(self, url: httpx.URL, pod_uid: str):
        self._url = url
        self._pod_uid = pod_uid
        self._registration: ImportReplyRegistration | None = None

    @classmethod
    def from_env(cls) -> ServingImportRegistration | None:
        raw = os.environ.get(REGISTRATION_URL_ENV, "")
        pod_uid = cloud_cell.canonical_app_id(os.environ.get(SERVING_POD_UID_ENV))
        if not raw or pod_uid is None:
            return None
        try:
            url = httpx.URL(raw)
        except httpx.InvalidURL:
            return None
        if (url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment
                or url.raw_path != REGISTRATION_PATH.encode("ascii")):
            return None
        return cls(url, pod_uid)

    def current(self) -> ImportReplyRegistration | None:
        registration = self._registration
        return registration if registration is not None and registration.expires_at > time.time() else None

    def lifespan(self, inner):
        @asynccontextmanager
        async def running(server):
            task = asyncio.create_task(self._run())
            try:
                async with inner(server) as state:
                    yield state
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                self._registration = None

        return running

    async def _run(self) -> None:
        await asyncio.sleep(secrets.randbelow(21))
        while True:
            try:
                key = await asyncio.to_thread(_pod_key, _KEY_PATH)
                tls = await asyncio.to_thread(ssl.create_default_context, cafile=str(_CREDENTIAL_PATH / "ca.pem"))
                async with httpx.AsyncClient(verify=tls, timeout=_REGISTRATION_TIMEOUT, trust_env=False) as client:
                    self._registration = await self._renew(client, key)
                renewal_at = self._registration.expires_at - 35 - secrets.randbelow(30)
                await asyncio.sleep(max(5, renewal_at - time.time()))
            except (TimeoutError, httpx.HTTPError, OSError, ValueError, RecursionError):
                # The last authenticated registration can answer until its deadline.
                await asyncio.sleep(10 + secrets.randbelow(20))

    async def _renew(self, client: httpx.AsyncClient, key: Ed25519PrivateKey) -> ImportReplyRegistration:
        with (_CREDENTIAL_PATH / "token").open("rb") as stream:
            token = stream.read(TOKEN_MAX_BYTES + 1).strip()
        if not token or len(token) > TOKEN_MAX_BYTES or not token.isascii():
            raise ValueError("the serving credential is unavailable")
        data = bytearray()
        async with asyncio.timeout(_REGISTRATION_TIMEOUT), client.stream(
            "POST", self._url, headers={"Authorization": f"Bearer {token.decode('ascii')}"},
            json=registration_request(key, pod_uid=self._pod_uid, token=token),
            follow_redirects=False,
        ) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes(chunk_size=_REGISTRATION_BYTES):
                if len(data) + len(chunk) > _REGISTRATION_BYTES:
                    raise ValueError("the serving registration reply is too large")
                data.extend(chunk)
        receipt = json.loads(data)
        if not isinstance(receipt, dict) or set(receipt) != {
            "pod_uid", "storage_binding_id", "registration_id", "expires_at",
        } or receipt["pod_uid"] != self._pod_uid:
            raise ValueError("the serving registration reply names another workload")
        binding = cloud_cell.canonical_app_id(receipt["storage_binding_id"])
        registration = cloud_cell.canonical_app_id(receipt["registration_id"])
        deadline = receipt["expires_at"]
        if binding is None or registration is None or type(deadline) is not int or deadline <= time.time():
            raise ValueError("the serving registration is unavailable")
        return ImportReplyRegistration(key, self._pod_uid, binding, registration, deadline)
