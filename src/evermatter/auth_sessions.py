"""Durable, Evermatter-owned MCP session records.

GitHub proves identity before this module is called.  Session validation is
deliberately local to Evermatter and never retains or revalidates an upstream token.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import errno
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from functools import partial
from pathlib import Path
from typing import Any, BinaryIO, Literal

if os.name == "nt":  # pragma: no cover - exercised on Windows deployments
    import msvcrt
else:  # pragma: no cover - branch selection is platform-specific
    import fcntl

import httpx
from anyio import CancelScope, CapacityLimiter, to_thread
from anyio.lowlevel import RunVar
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from key_value.aio.errors import DeserializationError
from key_value.aio.stores.filetree import FileTreeStore

from .remote_oauth_storage import RemoteOAuthStorage
from .session_validation_cache import (
    SessionStoreTelemetry,
    SessionValidationCache,
)
from .session_validation_cache import (
    session_store_telemetry as _default_session_store_telemetry,
)

logger = logging.getLogger(__name__)

# The scope names stay `exomem:*` (D0): registered clients and stored consents hold them.
READ_SCOPE = "exomem:read"
WRITE_SCOPE = "exomem:write"


@dataclass
class _ValidationCacheWorker:
    limiter: CapacityLimiter
    pending: int = 0
    epoch: int = 0
    publication: asyncio.Task | None = None


_VALIDATION_CACHE_WORKER = RunVar[_ValidationCacheWorker]("exomem_validation_cache_worker")
_DEFER_CACHE = contextvars.ContextVar("exomem_defer_session_cache", default=False)


@contextmanager
def defer_validation_cache():
    """Allow verified ingress to reply while optional outage evidence is published."""
    token = _DEFER_CACHE.set(True)
    try:
        yield
    finally:
        _DEFER_CACHE.reset(token)


def _validation_cache_worker() -> _ValidationCacheWorker:
    worker = _VALIDATION_CACHE_WORKER.get(None)
    if worker is None:
        worker = _ValidationCacheWorker(CapacityLimiter(1))
        _VALIDATION_CACHE_WORKER.set(worker)
    return worker


async def _validation_cache_io(
    operation: Callable, /, *args, best_effort: bool = False, defer: bool = False, invalidate: bool = False, **kwargs,
):
    """Serialize replica-local work and never queue more than one optional publication."""
    worker = _validation_cache_worker()
    if best_effort and worker.pending:
        return None  # A verified login can proceed without refreshing optional outage evidence.
    if invalidate:
        worker.epoch += 1
    preceding = worker.publication
    worker.pending += 1

    async def run():
        try:
            # Cache reads and invalidations must follow an already accepted publication.
            with CancelScope(shield=True):
                if preceding is not None:
                    await asyncio.shield(preceding)
                return await to_thread.run_sync(partial(operation, *args, **kwargs), limiter=worker.limiter)
        finally:
            worker.pending -= 1

    if not defer:
        return await run()

    async def publish():
        try:
            await run()
        except Exception:  # noqa: BLE001 - optional cache evidence never changes a verified bearer
            logger.warning("event=session_validation_cache_write_failed")
        finally:
            worker.publication = None

    worker.publication = asyncio.create_task(publish(), context=contextvars.Context())
    return None

_TOKEN_VERSION = "exo_s1"
_ACCESS_TOKEN_VERSION = "exo_a2"
_REFRESH_TOKEN_VERSION = "exo_r2"
_SCHEMA_VERSION = 1
_ACCESS_SCHEMA_VERSION = 2
ACCESS_TOKEN_TTL_SECONDS = 3600
# How long a retried refresh still gets the rotation it already earned. A retry
# is the same request sent again after the response was lost or slow; outside
# this window a second redemption is reuse and revokes the family. It must
# outlast the slowest response a client or the edge proxy waits for, plus one
# retry: Cloudflare gives an origin 100 s, and a busy service can answer a
# refresh later than a client's 30 s timeout.
REFRESH_RETRY_GRACE_SECONDS = 300
_TOKEN_PATTERN = re.compile(
    rf"^{_TOKEN_VERSION}\.(?P<session_id>[A-Za-z0-9_-]{{16,64}})\."
    r"(?P<secret>[A-Za-z0-9_-]{43,128})$"
)
_ACCESS_TOKEN_PATTERN = re.compile(
    rf"^{_ACCESS_TOKEN_VERSION}\.(?P<session_id>[A-Za-z0-9_-]{{16,64}})\."
    r"(?P<secret>[A-Za-z0-9_-]{43,128})$"
)
_REFRESH_TOKEN_PATTERN = re.compile(
    rf"^{_REFRESH_TOKEN_VERSION}\.(?P<family_id>[A-Za-z0-9_-]{{16,64}})\."
    r"(?P<sequence>0|[1-9][0-9]{0,19})\.(?P<proof>[A-Za-z0-9_-]{43})$"
)
_GENERATION_KEY = "current"
_MAX_ISSUANCE_ATTEMPTS = 8


class SessionStoreUnavailable(RuntimeError):
    """The authoritative session store or its cipher could not be used."""


class UnreadableRecord(SessionStoreUnavailable):
    """One stored value cannot be read as its record: that record is bad, the store itself answered."""


class InvalidRefreshToken(ValueError):
    """A refresh token is malformed, inactive, mismatched, or replayed."""


@dataclass(frozen=True)
class SessionKeys:
    hmac_key: bytes = field(repr=False)
    access_hmac_key: bytes = field(repr=False)
    refresh_hmac_key: bytes = field(repr=False)
    storage_key: bytes = field(repr=False)
    fingerprint: str


def _derive(root: bytes, *, salt: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(root)


def derive_session_keys(signing_root: str) -> SessionKeys:
    """Derive purpose-separated proof and storage keys from an explicit root."""
    if not signing_root or not signing_root.strip():
        raise ValueError("an explicit signing root is required")
    material = signing_root.encode("utf-8")
    # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
    hmac_key = _derive(
        material,
        salt=b"exomem-session-proof-v1",
        info=b"opaque MCP bearer HMAC",
    )
    access_hmac_key = _derive(
        material,
        salt=b"exomem-access-proof-v2",
        info=b"opaque OAuth access bearer HMAC",
    )
    refresh_hmac_key = _derive(
        material,
        salt=b"exomem-refresh-proof-v2",
        info=b"deterministic OAuth refresh rotation HMAC",
    )
    storage_key = _derive(
        material,
        salt=b"exomem-session-storage-v1",
        info=b"session record Fernet encryption",
    )
    fingerprint_key = _derive(
        material,
        salt=b"exomem-session-namespace-v1",
        info=b"non-secret root namespace fingerprint",
    )
    return SessionKeys(
        hmac_key=hmac_key,
        access_hmac_key=access_hmac_key,
        refresh_hmac_key=refresh_hmac_key,
        storage_key=storage_key,
        fingerprint=hashlib.sha256(fingerprint_key).hexdigest()[:16],
    )


@dataclass(frozen=True)
class ParsedSessionToken:
    session_id: str
    secret: str = field(repr=False)


class SessionTokenCodec:
    """Issue and verify versioned opaque session bearers."""

    def __init__(self, hmac_key: bytes):
        if len(hmac_key) < 32:
            raise ValueError("session HMAC key must contain at least 256 bits")
        self._hmac_key = hmac_key

    def issue(self) -> tuple[str, str, str]:
        session_id = secrets.token_urlsafe(18)
        secret = secrets.token_urlsafe(32)
        bearer = f"{_TOKEN_VERSION}.{session_id}.{secret}"
        return bearer, session_id, self.digest(bearer)

    @staticmethod
    def parse(bearer: str) -> ParsedSessionToken | None:
        if not isinstance(bearer, str):
            return None
        match = _TOKEN_PATTERN.fullmatch(bearer)
        if match is None:
            return None
        return ParsedSessionToken(
            session_id=match.group("session_id"),
            secret=match.group("secret"),
        )

    def digest(self, bearer: str) -> str:
        return hmac.new(self._hmac_key, bearer.encode("utf-8"), hashlib.sha256).hexdigest()

    def verify(self, bearer: str, expected_digest: str) -> bool:
        calculated = self.digest(bearer)
        return hmac.compare_digest(calculated, expected_digest)


class AccessTokenCodec(SessionTokenCodec):
    """Issue and verify expiring v2 OAuth access tokens."""

    def issue(self) -> tuple[str, str, str]:
        session_id = secrets.token_urlsafe(18)
        secret = secrets.token_urlsafe(32)
        bearer = f"{_ACCESS_TOKEN_VERSION}.{session_id}.{secret}"
        return bearer, session_id, self.digest(bearer)

    @staticmethod
    def parse(bearer: str) -> ParsedSessionToken | None:
        if not isinstance(bearer, str):
            return None
        match = _ACCESS_TOKEN_PATTERN.fullmatch(bearer)
        if match is None:
            return None
        return ParsedSessionToken(
            session_id=match.group("session_id"),
            secret=match.group("secret"),
        )


@dataclass(frozen=True)
class ParsedRefreshToken:
    family_id: str
    sequence: int
    proof: str = field(repr=False)


class RefreshTokenCodec:
    """Create deterministic, self-authenticating refresh descendants."""

    def __init__(self, hmac_key: bytes):
        if len(hmac_key) < 32:
            raise ValueError("refresh HMAC key must contain at least 256 bits")
        self._hmac_key = hmac_key

    def issue(self) -> tuple[str, str]:
        family_id = secrets.token_urlsafe(18)
        return self.token_for(family_id, 0), family_id

    def token_for(self, family_id: str, sequence: int) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", family_id) or sequence < 0:
            raise ValueError("invalid refresh family or sequence")
        prefix = f"{_REFRESH_TOKEN_VERSION}.{family_id}.{sequence}"
        proof = base64.urlsafe_b64encode(
            hmac.new(self._hmac_key, prefix.encode("ascii"), hashlib.sha256).digest()
        ).decode("ascii").rstrip("=")
        return f"{prefix}.{proof}"

    def parse(self, bearer: str) -> ParsedRefreshToken | None:
        if not isinstance(bearer, str):
            return None
        match = _REFRESH_TOKEN_PATTERN.fullmatch(bearer)
        if match is None:
            return None
        family_id = match.group("family_id")
        sequence = int(match.group("sequence"))
        expected = self.token_for(family_id, sequence).rsplit(".", 1)[1]
        proof = match.group("proof")
        if not hmac.compare_digest(proof, expected):
            return None
        return ParsedRefreshToken(
            family_id=family_id,
            sequence=sequence,
            proof=proof,
        )


@dataclass(frozen=True)
class SessionIdentity:
    github_user_id: int
    github_login: str

    def __post_init__(self) -> None:
        if isinstance(self.github_user_id, bool) or self.github_user_id <= 0:
            raise ValueError("GitHub identity requires a positive numeric user ID")
        login = self.github_login.strip().casefold()
        if not login:
            raise ValueError("GitHub identity requires a login")
        object.__setattr__(self, "github_login", login)


def _names_reading_alone(scopes: Sequence[str]) -> bool:
    """Whether the scopes allow reading and not writing. `offline_access` alone says nothing about either."""
    return READ_SCOPE in scopes and WRITE_SCOPE not in scopes


SessionStatus = Literal["active", "revoked"]


@dataclass(frozen=True)
class SessionRecord:
    schema_version: int
    session_id: str
    token_digest: str
    client_id: str
    scopes: tuple[str, ...]
    issuer: str
    audience: str
    github_user_id: int
    github_login: str
    issued_at: float
    generation: str
    status: SessionStatus
    expires_at: float | None = None
    family_id: str | None = None
    revoked_at: float | None = None
    revocation_reason: str | None = None
    #: Decided when the session is made. An earlier session has no such field and keeps what it had.
    reads_only: bool = False

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["scopes"] = list(self.scopes)
        if not self.reads_only:
            del value["reads_only"]  # every other session keeps its stored shape
        return value

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> SessionRecord:
        try:
            record = cls(
                schema_version=int(value["schema_version"]),
                session_id=str(value["session_id"]),
                token_digest=str(value["token_digest"]),
                client_id=str(value["client_id"]),
                scopes=tuple(str(scope) for scope in value["scopes"]),
                issuer=str(value["issuer"]),
                audience=str(value["audience"]),
                github_user_id=int(value["github_user_id"]),
                github_login=str(value["github_login"]),
                issued_at=float(value["issued_at"]),
                generation=str(value["generation"]),
                status=str(value["status"]),  # type: ignore[arg-type]
                expires_at=(
                    None if value.get("expires_at") is None else float(value["expires_at"])
                ),
                family_id=(
                    None if value.get("family_id") is None else str(value["family_id"])
                ),
                revoked_at=(
                    None if value.get("revoked_at") is None else float(value["revoked_at"])
                ),
                revocation_reason=(
                    None
                    if value.get("revocation_reason") is None
                    else str(value["revocation_reason"])
                ),
                reads_only=value.get("reads_only") is True,
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("invalid session record") from error
        if not record.structurally_valid():
            raise ValueError("invalid session record")
        return record

    def structurally_valid(self) -> bool:
        if self.schema_version not in {_SCHEMA_VERSION, _ACCESS_SCHEMA_VERSION}:
            return False
        if SessionTokenCodec.parse(f"{_TOKEN_VERSION}.{self.session_id}.{'a' * 43}") is None:
            return False
        if not re.fullmatch(r"[0-9a-f]{64}", self.token_digest):
            return False
        if not self.client_id or not self.issuer or not self.audience or not self.generation:
            return False
        if any(not scope for scope in self.scopes) or len(set(self.scopes)) != len(self.scopes):
            return False
        if self.github_user_id <= 0 or self.github_login != self.github_login.strip().casefold():
            return False
        if not self.github_login or not math.isfinite(self.issued_at) or self.issued_at <= 0:
            return False
        if self.schema_version == _SCHEMA_VERSION:
            if self.expires_at is not None or self.family_id is not None:
                return False
        elif (
            self.expires_at is None
            or not math.isfinite(self.expires_at)
            or self.expires_at <= self.issued_at
            or self.family_id is None
            or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", self.family_id)
        ):
            return False
        if self.status == "active":
            return self.revoked_at is None and self.revocation_reason is None
        if self.status == "revoked":
            return (
                self.revoked_at is not None
                and math.isfinite(self.revoked_at)
                and bool(self.revocation_reason)
            )
        return False


@dataclass(frozen=True)
class RefreshFamilyRecord:
    schema_version: int
    family_id: str
    client_id: str
    scopes: tuple[str, ...]
    issuer: str
    audience: str
    github_user_id: int
    github_login: str
    created_at: float
    generation: str
    status: SessionStatus
    revoked_at: float | None = None
    revocation_reason: str | None = None
    #: Set only for an `issue_expiring` family; the family is inactive from then on.
    expires_at: float | None = None
    #: Decided at the sign-in. Each session of the family takes it over, whatever scopes its renewal names.
    reads_only: bool = False

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["scopes"] = list(self.scopes)
        if self.expires_at is None:
            del value["expires_at"]  # every other family keeps its stored shape
        if not self.reads_only:
            del value["reads_only"]
        return value

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> RefreshFamilyRecord:
        try:
            record = cls(
                schema_version=int(value["schema_version"]),
                family_id=str(value["family_id"]),
                client_id=str(value["client_id"]),
                scopes=tuple(str(scope) for scope in value["scopes"]),
                issuer=str(value["issuer"]),
                audience=str(value["audience"]),
                github_user_id=int(value["github_user_id"]),
                github_login=str(value["github_login"]),
                created_at=float(value["created_at"]),
                generation=str(value["generation"]),
                status=str(value["status"]),  # type: ignore[arg-type]
                revoked_at=(
                    None if value.get("revoked_at") is None else float(value["revoked_at"])
                ),
                revocation_reason=(
                    None
                    if value.get("revocation_reason") is None
                    else str(value["revocation_reason"])
                ),
                expires_at=None if value.get("expires_at") is None else float(value["expires_at"]),
                reads_only=value.get("reads_only") is True,
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("invalid refresh family record") from error
        if not record.structurally_valid():
            raise ValueError("invalid refresh family record")
        return record

    def structurally_valid(self) -> bool:
        if self.schema_version != _ACCESS_SCHEMA_VERSION:
            return False
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", self.family_id):
            return False
        if not self.client_id or not self.issuer or not self.audience or not self.generation:
            return False
        if any(not scope for scope in self.scopes) or len(set(self.scopes)) != len(self.scopes):
            return False
        if self.github_user_id <= 0 or self.github_login != self.github_login.strip().casefold():
            return False
        if not self.github_login or not math.isfinite(self.created_at) or self.created_at <= 0:
            return False
        if self.expires_at is not None and (not math.isfinite(self.expires_at) or self.expires_at <= 0):
            return False
        if self.status == "active":
            return self.revoked_at is None and self.revocation_reason is None
        if self.status == "revoked":
            return (
                self.revoked_at is not None
                and math.isfinite(self.revoked_at)
                and bool(self.revocation_reason)
            )
        return False


@dataclass(frozen=True)
class _ExpiringEntry:
    """The expiring-session ledger's entry for one `issue_expiring` session, written before its records.

    Its key starts with a tag of the client and then the expiry, rounded up and zero-padded. So the sweep picks
    one client's entries from the key list alone, and a sorted list puts the ended ones first.
    """

    client_id: str
    session_id: str
    family_id: str
    expires_at: float

    @property
    def key(self) -> str:
        return f"{self.prefix(self.client_id)}{math.ceil(self.expires_at):012d}.{self.session_id}"

    @staticmethod
    def prefix(client_id: str) -> str:
        # A digest, not the label: a client ID may hold any character, a key must stay a plain file name.
        return hashlib.sha256(client_id.encode()).hexdigest()[:16] + "."

    @staticmethod
    def expiry_of(key: str) -> int | None:
        expiry = key.split(".")[1] if key.count(".") >= 2 else ""
        return int(expiry) if expiry.isdigit() else None

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": 1, **asdict(self)}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> _ExpiringEntry:
        try:
            return cls(str(value["client_id"]), str(value["session_id"]), str(value["family_id"]),
                       float(value["expires_at"]))
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("invalid expiring-session ledger entry") from error


@dataclass(frozen=True)
class RefreshRedemptionRecord:
    schema_version: int
    family_id: str
    sequence: int
    claim_id: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> RefreshRedemptionRecord:
        try:
            record = cls(
                schema_version=int(value["schema_version"]),
                family_id=str(value["family_id"]),
                sequence=int(value["sequence"]),
                claim_id=str(value["claim_id"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("invalid refresh redemption record") from error
        if (
            record.schema_version != _ACCESS_SCHEMA_VERSION
            or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", record.family_id)
            or record.sequence < 0
            or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", record.claim_id)
        ):
            raise ValueError("invalid refresh redemption record")
        return record


@dataclass(frozen=True)
class RefreshGrant:
    family_id: str
    sequence: int
    client_id: str
    scopes: tuple[str, ...]


@dataclass(frozen=True)
class GenerationRecord:
    schema_version: int
    generation: str
    created_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> GenerationRecord:
        try:
            record = cls(
                schema_version=int(value["schema_version"]),
                generation=str(value["generation"]),
                created_at=float(value["created_at"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("invalid generation record") from error
        if (
            record.schema_version != _SCHEMA_VERSION
            or not record.generation
            or not math.isfinite(record.created_at)
            or record.created_at <= 0
        ):
            raise ValueError("invalid generation record")
        return record


class _EncryptedStorage:
    def __init__(self, storage: Any, storage_key: bytes):
        self.raw = storage
        self._fernet = Fernet(base64.urlsafe_b64encode(storage_key))

    @staticmethod
    def _unavailable(action: str, error: Exception) -> SessionStoreUnavailable:
        return SessionStoreUnavailable(f"session store {action} unavailable: {error}")

    def _encrypt(self, value: Mapping[str, Any]) -> dict[str, Any]:
        try:
            payload = json.dumps(dict(value), separators=(",", ":"), sort_keys=True).encode()
            ciphertext = self._fernet.encrypt(payload).decode("ascii")
        except Exception as error:  # pragma: no cover - defensive cipher boundary
            raise SessionStoreUnavailable("session record encryption failed") from error
        return {"__encrypted_data__": ciphertext, "__encryption_version__": 1}

    def _decrypt(self, value: Mapping[str, Any]) -> dict[str, Any]:
        try:
            if value.get("__encryption_version__") != 1:
                raise ValueError("unsupported encryption version")
            ciphertext = value["__encrypted_data__"]
            if not isinstance(ciphertext, str):
                raise TypeError("ciphertext must be text")
            decoded = self._fernet.decrypt(ciphertext.encode("ascii"))
            result = json.loads(decoded)
            if not isinstance(result, dict):
                raise TypeError("decrypted record must be an object")
            return result
        except (InvalidToken, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise UnreadableRecord("session record decrypt failed") from error

    async def get(self, key: str, *, collection: str) -> dict[str, Any] | None:
        try:
            value = await self.raw.get(key, collection=collection)
        except UnreadableRecord:
            raise
        except Exception as error:
            raise self._unavailable("read", error) from error
        return None if value is None else self._decrypt(value)

    async def put(self, key: str, value: Mapping[str, Any], *, collection: str) -> None:
        encrypted = self._encrypt(value)
        try:
            await self.raw.put(key, encrypted, collection=collection)
        except Exception as error:
            raise self._unavailable("write", error) from error

    async def put_if_absent(
        self,
        key: str,
        value: Mapping[str, Any],
        *,
        collection: str,
        ttl: float | None = None,
    ) -> bool:
        encrypted = self._encrypt(value)
        try:
            operation = getattr(self.raw, "put_if_absent", None)
            if operation is None:
                raise SessionStoreUnavailable(
                    "session store lacks atomic put-if-absent support"
                )
            return bool(
                await operation(
                    key,
                    encrypted,
                    collection=collection,
                    ttl=ttl,
                )
            )
        except Exception as error:
            if isinstance(error, SessionStoreUnavailable):
                raise
            raise self._unavailable("atomic write", error) from error

    async def delete(self, key: str, *, collection: str) -> bool:
        try:
            return bool(await self.raw.delete(key, collection=collection))
        except Exception as error:
            raise self._unavailable("delete", error) from error

    async def list_keys(self, *, collection: str) -> list[str]:
        operation = getattr(self.raw, "list_keys", None)
        if operation is None:
            operation = getattr(self.raw, "keys", None)
        if operation is None:
            raise SessionStoreUnavailable("session store does not support key enumeration")
        try:
            keys = await operation(collection=collection)
            return [str(key) for key in keys]
        except Exception as error:
            raise self._unavailable("enumeration", error) from error


class _InterprocessFileLock:
    """Portable advisory lock automatically released when its process exits."""

    def __init__(
        self,
        path: Path,
        *,
        timeout: float = 10.0,
    ):
        self.path = path
        self.timeout = timeout
        self._handle: BinaryIO | None = None

    def _try_acquire(self) -> bool:
        handle = self.path.open("a+b")
        try:
            if os.name == "nt":  # pragma: no cover - exercised on Windows deployments
                handle.seek(0)
                if not handle.read(1):
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            handle.close()
            if error.errno in {errno.EACCES, errno.EAGAIN}:
                return False
            raise
        self._handle = handle
        return True

    async def __aenter__(self) -> _InterprocessFileLock:
        deadline = time.monotonic() + self.timeout
        while True:
            if self._try_acquire():
                return self
            if time.monotonic() >= deadline:
                raise SessionStoreUnavailable(
                    "timed out acquiring the local session-store lock"
                ) from None
            await asyncio.sleep(0.01)

    async def __aexit__(self, *_: object) -> None:
        if self._handle is None:
            return
        if os.name == "nt":  # pragma: no cover - exercised on Windows deployments
            self._handle.seek(0)
            msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        self._handle.close()
        self._handle = None


class _LocalFileBackend:
    """FileTreeStore with single-node atomic initialization and key listing."""

    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock_directory = self.directory / ".exomem-session-locks"
        self._lock_directory.mkdir(parents=True, exist_ok=True)
        self.store = FileTreeStore(data_directory=self.directory)

    async def get(self, key: str, *, collection: str | None = None) -> dict[str, Any] | None:
        try:
            return await self.store.get(key, collection=collection)
        except DeserializationError as error:
            raise UnreadableRecord("session record file is damaged") from error

    async def put(
        self,
        key: str,
        value: Mapping[str, Any],
        *,
        collection: str | None = None,
        ttl: float | None = None,
    ) -> None:
        await self.store.put(key, value, collection=collection, ttl=ttl)

    async def put_if_absent(
        self,
        key: str,
        value: Mapping[str, Any],
        *,
        collection: str | None = None,
        ttl: float | None = None,
    ) -> bool:
        async with _InterprocessFileLock(self._lock_path(key, collection)):
            if await self.store.get(key, collection=collection) is not None:
                return False
            await self.store.put(key, value, collection=collection, ttl=ttl)
            return True

    def _lock_path(self, key: str, collection: str | None) -> Path:
        collection_name = collection or "default"
        lock_name = hashlib.sha256(f"{collection_name}\0{key}".encode()).hexdigest()
        return self._lock_directory / f"{lock_name}.lock"

    async def delete(self, key: str, *, collection: str | None = None) -> bool:
        """Delete the record and the lock file its `put_if_absent` left. Only for a key nothing will write again."""
        deleted = await self.store.delete(key, collection=collection)
        self._lock_path(key, collection).unlink(missing_ok=True)
        return deleted

    async def list_keys(self, *, collection: str | None = None) -> list[str]:
        collection_name = collection or "default"
        directory = self.directory / collection_name
        if not directory.exists():
            return []
        return sorted(path.stem for path in directory.glob("*.json") if path.is_file())


class SessionAuthority:
    """Authoritative encrypted store for durable Evermatter MCP sessions."""

    def __init__(
        self,
        *,
        storage: Any,
        signing_root: str,
        issuer: str,
        audience: str,
        clock: Callable[[], float] = time.time,
        validation_cache: SessionValidationCache | None = None,
        stale_grace_seconds: float = 0.0,
        session_store_telemetry: SessionStoreTelemetry | None = None,
        allowed_github_user_id: int | None = None,
    ):
        if not issuer or not audience:
            raise ValueError("session issuer and audience are required")
        if allowed_github_user_id is not None and (
            isinstance(allowed_github_user_id, bool) or allowed_github_user_id <= 0
        ):
            raise ValueError("the allowed GitHub user ID must be a positive integer")
        if not math.isfinite(stale_grace_seconds) or stale_grace_seconds < 0:
            raise ValueError("session stale grace must be a non-negative finite number")
        keys = derive_session_keys(signing_root)
        self.fingerprint = keys.fingerprint
        self.issuer = issuer
        self.audience = audience
        self.clock = clock
        self.codec = SessionTokenCodec(keys.hmac_key)
        self.access_codec = AccessTokenCodec(keys.access_hmac_key)
        self.refresh_codec = RefreshTokenCodec(keys.refresh_hmac_key)
        # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
        self.sessions_collection = f"exomem-auth-sessions-v1-{keys.fingerprint}"
        self.generations_collection = f"exomem-auth-generations-v1-{keys.fingerprint}"
        self.refresh_families_collection = (
            f"exomem-auth-refresh-families-v2-{keys.fingerprint}"
        )
        self.refresh_redemptions_collection = (
            f"exomem-auth-refresh-redemptions-v2-{keys.fingerprint}"
        )
        self.refresh_grace_collection = (
            f"exomem-auth-refresh-grace-v2-{keys.fingerprint}"
        )
        # Holds only the expiring sessions not yet removed, so the sweep never lists the sessions collection.
        self.expiring_collection = f"exomem-auth-expiring-v1-{keys.fingerprint}"
        self._storage = _EncryptedStorage(storage, keys.storage_key)
        self._validation_cache = validation_cache
        self._stale_grace_seconds = float(stale_grace_seconds)
        self._session_store_telemetry = (
            session_store_telemetry or _default_session_store_telemetry
        )
        # The account currently allowed to sign in. A session or refresh family
        # of any other account is suspended: it is refused while that account is
        # not allowed and validates again if it is re-allowed, so a mistaken edit
        # of EVERMATTER_GITHUB_USER_ID never forces every client to re-authorize.
        # Ending a former account's sessions for good is `evermatter auth revoke
        # --all` (a generation bump). None (no configured account) keeps
        # validating exactly as before.
        self.allowed_github_user_id = allowed_github_user_id

    def _identity_allowed(self, github_user_id: int) -> bool:
        return (
            self.allowed_github_user_id is None
            or github_user_id == self.allowed_github_user_id
        )

    @classmethod
    def local(
        cls,
        *,
        directory: Path,
        signing_root: str,
        issuer: str,
        audience: str,
        clock: Callable[[], float] = time.time,
        allowed_github_user_id: int | None = None,
    ) -> SessionAuthority:
        return cls(
            storage=_LocalFileBackend(directory),
            signing_root=signing_root,
            issuer=issuer,
            audience=audience,
            clock=clock,
            allowed_github_user_id=allowed_github_user_id,
        )

    @classmethod
    def remote(
        cls,
        *,
        url: str,
        namespace: str,
        storage_token: str,
        signing_root: str,
        issuer: str,
        audience: str,
        timeout: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        validation_cache: SessionValidationCache | None = None,
        stale_grace_seconds: float = 0.0,
        session_store_telemetry: SessionStoreTelemetry | None = None,
        allowed_github_user_id: int | None = None,
    ) -> SessionAuthority:
        if not storage_token or not storage_token.strip():
            raise ValueError("a non-empty OAuth storage token is required for HA sessions")
        storage = RemoteOAuthStorage(
            url=url,
            namespace=namespace,
            token=storage_token.strip(),
            timeout=timeout,
            cache_ttl=0,
            transport=transport,
        )
        return cls(
            storage=storage,
            signing_root=signing_root,
            issuer=issuer,
            audience=audience,
            clock=clock,
            validation_cache=validation_cache,
            stale_grace_seconds=stale_grace_seconds,
            session_store_telemetry=session_store_telemetry,
            allowed_github_user_id=allowed_github_user_id,
        )

    def _new_generation(self) -> GenerationRecord:
        return GenerationRecord(
            schema_version=_SCHEMA_VERSION,
            generation=secrets.token_urlsafe(24),
            created_at=float(self.clock()),
        )

    async def current_generation(self) -> str:
        raw = await self._storage.get(
            _GENERATION_KEY, collection=self.generations_collection
        )
        if raw is not None:
            try:
                return GenerationRecord.from_dict(raw).generation
            except ValueError as error:
                raise SessionStoreUnavailable("session generation record is corrupt") from error

        proposed = self._new_generation()
        created = await self._storage.put_if_absent(
            _GENERATION_KEY,
            proposed.to_dict(),
            collection=self.generations_collection,
        )
        if created:
            return proposed.generation
        raw = await self._storage.get(
            _GENERATION_KEY, collection=self.generations_collection
        )
        if raw is None:
            raise SessionStoreUnavailable("session generation disappeared during initialization")
        try:
            return GenerationRecord.from_dict(raw).generation
        except ValueError as error:
            raise SessionStoreUnavailable("session generation record is corrupt") from error

    async def has_generation(self) -> bool:
        """Whether this store holds a generation record for this signing key; unlike a read of it, creates none."""
        raw = await self._storage.get(_GENERATION_KEY, collection=self.generations_collection)
        return raw is not None

    def generation_place(self) -> str:
        """Where the generation record is, for a person who has to delete it."""
        directory = getattr(self._storage.raw, "directory", None)
        if directory is not None:
            return f"the file {directory / self.generations_collection / f'{_GENERATION_KEY}.json'}"
        return f"the key {_GENERATION_KEY!r} of the collection {self.generations_collection!r} in the shared storage"

    async def replace_generation(self) -> str:
        replacement = self._new_generation()
        await self._storage.put(
            _GENERATION_KEY,
            replacement.to_dict(),
            collection=self.generations_collection,
        )
        if self._validation_cache is not None:
            await _validation_cache_io(self._validation_cache.clear, invalidate=True)
        return replacement.generation

    @staticmethod
    def _normalize_scopes(scopes: Sequence[str]) -> tuple[str, ...]:
        normalized = tuple(dict.fromkeys(str(scope) for scope in scopes))
        if any(not scope for scope in normalized):
            raise ValueError("session scopes must be non-empty")
        return normalized

    async def issue(
        self,
        *,
        client_id: str,
        scopes: Sequence[str],
        identity: SessionIdentity,
    ) -> tuple[str, SessionRecord]:
        if not client_id:
            raise ValueError("session client ID is required")
        normalized_scopes = self._normalize_scopes(scopes)
        if not isinstance(identity, SessionIdentity):
            raise TypeError("session identity is required")

        for _ in range(_MAX_ISSUANCE_ATTEMPTS):
            generation = await self.current_generation()
            bearer, session_id, digest = self.codec.issue()
            record = SessionRecord(
                schema_version=_SCHEMA_VERSION,
                session_id=session_id,
                token_digest=digest,
                client_id=client_id,
                scopes=normalized_scopes,
                issuer=self.issuer,
                audience=self.audience,
                github_user_id=identity.github_user_id,
                github_login=identity.github_login,
                issued_at=float(self.clock()),
                generation=generation,
                status="active",
                reads_only=_names_reading_alone(normalized_scopes),
            )
            created = await self._storage.put_if_absent(
                session_id,
                record.to_dict(),
                collection=self.sessions_collection,
            )
            if not created:  # astronomically unlikely random session-ID collision
                continue
            observed_generation = await self.current_generation()
            if observed_generation == generation:
                return bearer, record
            await self._write_tombstone(record, reason="generation-changed-during-issuance")
        raise SessionStoreUnavailable("could not issue a generation-stable session")

    async def _load_family(self, family_id: str) -> RefreshFamilyRecord | None:
        raw = await self._storage.get(
            family_id,
            collection=self.refresh_families_collection,
        )
        if raw is None:
            return None
        try:
            family = RefreshFamilyRecord.from_dict(raw)
        except ValueError as error:
            raise UnreadableRecord("refresh family record is corrupt") from error
        if family.family_id != family_id:
            raise UnreadableRecord("refresh family record does not match its authoritative storage key")
        return family

    async def _family_is_active(self, family: RefreshFamilyRecord) -> bool:
        return (
            family.status == "active"
            and (family.expires_at is None or float(self.clock()) < family.expires_at)
            and family.issuer == self.issuer
            and family.audience == self.audience
            and self._identity_allowed(family.github_user_id)
            and family.generation == await self.current_generation()
        )

    async def _issue_access_for_family(
        self,
        family: RefreshFamilyRecord,
        *,
        scopes: Sequence[str],
        issued: tuple[str, str, str] | None = None,
        expires_at: float | None = None,
    ) -> tuple[str, SessionRecord]:
        """Store an access session of `family`; `issued` and `expires_at` fix its ids and expiry beforehand."""
        normalized_scopes = self._normalize_scopes(scopes)
        if any(scope not in family.scopes for scope in normalized_scopes):
            raise InvalidRefreshToken("refresh scopes exceed the family grant")
        # A renewal can give up writing. An earlier family that names reading alone keeps what it could do.
        reads_only = family.reads_only or (
            _names_reading_alone(normalized_scopes) and not _names_reading_alone(family.scopes)
        )
        for _ in range(_MAX_ISSUANCE_ATTEMPTS):
            issued_at = float(self.clock())
            bearer, session_id, digest = issued if issued is not None else self.access_codec.issue()
            record = SessionRecord(
                schema_version=_ACCESS_SCHEMA_VERSION,
                session_id=session_id,
                token_digest=digest,
                client_id=family.client_id,
                scopes=normalized_scopes,
                issuer=family.issuer,
                audience=family.audience,
                github_user_id=family.github_user_id,
                github_login=family.github_login,
                issued_at=issued_at,
                generation=family.generation,
                status="active",
                expires_at=issued_at + ACCESS_TOKEN_TTL_SECONDS if expires_at is None else expires_at,
                family_id=family.family_id,
                reads_only=reads_only,
            )
            created = await self._storage.put_if_absent(
                session_id,
                record.to_dict(),
                collection=self.sessions_collection,
            )
            if not created:
                if issued is not None:  # its ids are already in the expiring-session ledger
                    raise SessionStoreUnavailable("an access session ID collided")
                continue
            current_family = await self._load_family(family.family_id)
            if current_family is not None and await self._family_is_active(current_family):
                return bearer, record
            await self._write_tombstone(record, reason="refresh-family-inactive")
            raise InvalidRefreshToken("refresh family is inactive")
        raise SessionStoreUnavailable("could not issue an OAuth access token")

    async def issue_offline(
        self,
        *,
        client_id: str,
        scopes: Sequence[str],
        identity: SessionIdentity,
    ) -> tuple[str, SessionRecord, str]:
        """Issue a one-hour access token and durable refresh family."""
        if not client_id:
            raise ValueError("session client ID is required")
        normalized_scopes = self._normalize_scopes(scopes)
        if "offline_access" not in normalized_scopes:
            raise ValueError("offline issuance requires the offline_access scope")
        if not isinstance(identity, SessionIdentity):
            raise TypeError("session identity is required")

        for _ in range(_MAX_ISSUANCE_ATTEMPTS):
            generation = await self.current_generation()
            refresh_token, family_id = self.refresh_codec.issue()
            family = RefreshFamilyRecord(
                schema_version=_ACCESS_SCHEMA_VERSION,
                family_id=family_id,
                client_id=client_id,
                scopes=normalized_scopes,
                issuer=self.issuer,
                audience=self.audience,
                github_user_id=identity.github_user_id,
                github_login=identity.github_login,
                created_at=float(self.clock()),
                generation=generation,
                status="active",
                reads_only=_names_reading_alone(normalized_scopes),
            )
            created = await self._storage.put_if_absent(
                family_id,
                family.to_dict(),
                collection=self.refresh_families_collection,
            )
            if not created:
                continue
            if generation != await self.current_generation():
                await self._revoke_family(family_id, reason="generation-changed-during-issuance")
                continue
            try:
                access_token, access_record = await self._issue_access_for_family(
                    family,
                    scopes=normalized_scopes,
                )
            except InvalidRefreshToken:
                continue
            return access_token, access_record, refresh_token
        raise SessionStoreUnavailable("could not issue a generation-stable refresh family")

    async def issue_expiring(
        self,
        *,
        client_id: str,
        scopes: Sequence[str],
        identity: SessionIdentity,
        ttl_seconds: float,
    ) -> tuple[str, SessionRecord]:
        """Issue a session that expires `ttl_seconds` from now, for one short task, and hand out no refresh token.

        It is an access session with a refresh family of its own, both expiring at the same instant: a durable
        session (schema 1) cannot carry an expiry. Its ids go into the expiring-session ledger before either record
        is written, so `sweep_expiring` finds whatever a cut-short mint or a killed run leaves behind.
        """
        if not client_id:
            raise ValueError("session client ID is required")
        if not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise ValueError("a session's lifetime must be a positive number of seconds")
        normalized_scopes = self._normalize_scopes(scopes)
        if not isinstance(identity, SessionIdentity):
            raise TypeError("session identity is required")
        generation = await self.current_generation()
        expires_at = float(self.clock()) + ttl_seconds
        _, family_id = self.refresh_codec.issue()
        issued = self.access_codec.issue()
        entry = _ExpiringEntry(client_id, issued[1], family_id, expires_at)
        await self._storage.put(entry.key, entry.to_dict(), collection=self.expiring_collection)
        family = RefreshFamilyRecord(
            schema_version=_ACCESS_SCHEMA_VERSION,
            family_id=family_id,
            client_id=client_id,
            scopes=normalized_scopes,
            issuer=self.issuer,
            audience=self.audience,
            github_user_id=identity.github_user_id,
            github_login=identity.github_login,
            created_at=float(self.clock()),
            generation=generation,
            status="active",
            expires_at=expires_at,
            reads_only=_names_reading_alone(normalized_scopes),
        )
        if not await self._storage.put_if_absent(
            family_id, family.to_dict(), collection=self.refresh_families_collection,
        ):
            raise SessionStoreUnavailable("a refresh family ID collided")
        if generation != await self.current_generation():
            await self._revoke_family(family_id, reason="generation-changed-during-issuance")
            raise SessionStoreUnavailable("the session generation changed during issuance")
        return await self._issue_access_for_family(
            family, scopes=normalized_scopes, issued=issued, expires_at=expires_at,
        )

    async def validate_refresh(
        self,
        bearer: str,
        *,
        client_id: str,
    ) -> RefreshGrant | None:
        parsed = self.refresh_codec.parse(bearer)
        if parsed is None:
            logger.info("event=refresh_rejected reason=unreadable_token")
            return None
        family = await self._load_family(parsed.family_id)
        refused = None
        if family is None:
            refused = "family_absent"
        elif family.client_id != client_id:
            refused = "client_mismatch"
        elif not await self._family_is_active(family):
            refused = f"family_{family.status}" if family.status != "active" else "family_not_valid_here"
        if refused is not None:
            logger.info("event=refresh_rejected reason=%s", refused)
            return None
        return RefreshGrant(
            family_id=family.family_id,
            sequence=parsed.sequence,
            client_id=family.client_id,
            scopes=family.scopes,
        )

    async def rotate_refresh(
        self,
        bearer: str,
        *,
        client_id: str,
        scopes: Sequence[str],
    ) -> tuple[str, SessionRecord, str]:
        grant = await self.validate_refresh(bearer, client_id=client_id)
        if grant is None:
            raise InvalidRefreshToken("refresh token is invalid or inactive")
        normalized_scopes = self._normalize_scopes(scopes)
        if any(scope not in grant.scopes for scope in normalized_scopes):
            raise InvalidRefreshToken("refresh scopes exceed the family grant")

        receipt_key = f"{grant.family_id}.{grant.sequence}"

        def parse_redemption(
            raw: Mapping[str, Any],
            *,
            label: str,
        ) -> RefreshRedemptionRecord:
            try:
                record = RefreshRedemptionRecord.from_dict(raw)
            except ValueError as error:
                raise SessionStoreUnavailable(f"refresh {label} record is corrupt") from error
            if record.family_id != grant.family_id or record.sequence != grant.sequence:
                raise SessionStoreUnavailable(
                    f"refresh {label} does not match its authoritative storage key"
                )
            return record

        raw_receipt = await self._storage.get(
            receipt_key,
            collection=self.refresh_redemptions_collection,
        )
        receipt_created = False
        if raw_receipt is None:
            proposed = RefreshRedemptionRecord(
                schema_version=_ACCESS_SCHEMA_VERSION,
                family_id=grant.family_id,
                sequence=grant.sequence,
                claim_id=secrets.token_urlsafe(18),
            )
            grace_created = await self._storage.put_if_absent(
                receipt_key,
                proposed.to_dict(),
                collection=self.refresh_grace_collection,
                ttl=REFRESH_RETRY_GRACE_SECONDS,
            )
            if grace_created:
                grace = proposed
            else:
                raw_grace = await self._storage.get(
                    receipt_key,
                    collection=self.refresh_grace_collection,
                )
                if raw_grace is None:
                    raise SessionStoreUnavailable(
                        "refresh grace disappeared during an atomic claim"
                    )
                grace = parse_redemption(raw_grace, label="grace")
            receipt_created = await self._storage.put_if_absent(
                receipt_key,
                grace.to_dict(),
                collection=self.refresh_redemptions_collection,
            )
            if receipt_created:
                receipt = grace
            else:
                raw_receipt = await self._storage.get(
                    receipt_key,
                    collection=self.refresh_redemptions_collection,
                )
                if raw_receipt is None:
                    raise SessionStoreUnavailable(
                        "refresh redemption disappeared after an atomic claim"
                    )
                receipt = parse_redemption(raw_receipt, label="redemption")
        else:
            receipt = parse_redemption(raw_receipt, label="redemption")

        # Only an existing redemption can be a replay. Storage delay does not
        # turn the atomic first-redemption winner into token reuse.
        if not receipt_created:
            raw_grace = await self._storage.get(
                receipt_key,
                collection=self.refresh_grace_collection,
            )
            grace = (
                None
                if raw_grace is None
                else parse_redemption(raw_grace, label="grace")
            )
            if grace is None or grace.claim_id != receipt.claim_id:
                await self._revoke_family(
                    grant.family_id,
                    reason="refresh-token-reuse",
                )
                raise InvalidRefreshToken("refresh token reuse detected")

        family = await self._load_family(grant.family_id)
        if family is None or not await self._family_is_active(family):
            raise InvalidRefreshToken("refresh family is inactive")
        access_token, access_record = await self._issue_access_for_family(
            family,
            scopes=normalized_scopes,
        )
        next_refresh = self.refresh_codec.token_for(
            grant.family_id,
            grant.sequence + 1,
        )
        return access_token, access_record, next_refresh

    async def _load_session_for_bearer(self, bearer: str) -> SessionRecord | None:
        parsed = self.codec.parse(bearer)
        codec: SessionTokenCodec = self.codec
        expected_schema = _SCHEMA_VERSION
        if parsed is None:
            parsed = self.access_codec.parse(bearer)
            codec = self.access_codec
            expected_schema = _ACCESS_SCHEMA_VERSION
        if parsed is None:
            return None
        raw = await self._storage.get(parsed.session_id, collection=self.sessions_collection)
        if raw is None:
            return None
        try:
            record = SessionRecord.from_dict(raw)
        except ValueError:
            return None
        if record.session_id != parsed.session_id:
            raise SessionStoreUnavailable(
                "session record does not match its authoritative storage key"
            )
        if record.schema_version != expected_schema or not codec.verify(
            bearer, record.token_digest
        ):
            return None
        return record

    async def _validate_authoritatively(self, bearer: str) -> SessionRecord | None:
        # Every rejection below reaches the client as an indistinguishable 401.
        # Without a server-side reason, an operator seeing clients logged out
        # cannot tell an expiry from a rotated signing key from a bumped
        # generation, and the records are encrypted at rest so the files answer
        # nothing either. These lines name the branch and nothing else: no
        # bearer, no digest, no identity.
        record = await self._load_session_for_bearer(bearer)
        if record is None:
            logger.info("event=session_rejected reason=no_matching_record")
            return None
        return await self._validate_record_authoritatively(record)

    async def _bound_record(
        self, *, session_id: str, generation: str, client_id: str,
    ) -> SessionRecord | None:
        """The stored session a delegation binds, if it names that generation and client."""
        raw = await self._storage.get(session_id, collection=self.sessions_collection)
        if raw is None:
            return None
        try:
            record = SessionRecord.from_dict(raw)
        except ValueError:
            return None
        if record.session_id != session_id:
            raise SessionStoreUnavailable("session record does not match its authoritative storage key")
        if record.generation != generation or record.client_id != client_id:
            return None
        return record

    async def validate_binding(
        self, *, session_id: str, generation: str, client_id: str,
    ) -> SessionRecord | None:
        """Recheck a server-authenticated delegation without retaining its bearer.

        Callers authenticate the delegation before supplying this binding.
        Current authoritative state prevents a revoked login outliving its
        download; a store failure costs only that delegated request.
        """
        record = await self._bound_record(
            session_id=session_id, generation=generation, client_id=client_id,
        )
        return None if record is None else await self._validate_record_authoritatively(record)

    async def revalidate_login(
        self, *, session_id: str, generation: str, client_id: str,
    ) -> SessionRecord | None:
        """Recheck a bound login for background work that outlives the request that began it.

        Every check of ``validate_binding`` applies except an access session's own
        expiry, which a refresh family stands in for: the family must still be active
        for the same client. A session without an expiry has no family and is
        rechecked as ``validate_binding`` does.
        """
        raw = self._storage.raw
        async with raw.connected_lookup() if isinstance(raw, RemoteOAuthStorage) else nullcontext():
            record = await self._bound_record(
                session_id=session_id, generation=generation, client_id=client_id,
            )
            if record is None:
                return None
            return await self._validate_record_authoritatively(record, outlive_access_token=True)

    async def _validate_record_authoritatively(
        self, record: SessionRecord, *, outlive_access_token: bool = False,
    ) -> SessionRecord | None:
        if record.status != "active":
            logger.info(
                "event=session_rejected reason=status status=%s", record.status
            )
            return None
        if record.issuer != self.issuer or record.audience != self.audience:
            logger.info("event=session_rejected reason=issuer_or_audience_mismatch")
            return None
        if not self._identity_allowed(record.github_user_id):
            logger.info("event=session_rejected reason=identity_not_allowed")
            return None
        family_login = outlive_access_token and record.schema_version == _ACCESS_SCHEMA_VERSION
        # The final family check reads the authoritative generation after both bound records.
        # Bearer validation keeps its early check so a later outage cannot mask a revocation.
        if not family_login and record.generation != await self.current_generation():
            logger.info("event=session_rejected reason=generation_mismatch")
            return None
        if record.schema_version == _ACCESS_SCHEMA_VERSION:
            if not outlive_access_token and (
                record.expires_at is None or float(self.clock()) >= record.expires_at
            ):
                logger.info(
                    "event=session_rejected reason=expired age_seconds=%s",
                    None
                    if record.expires_at is None
                    else round(float(self.clock()) - record.expires_at, 1),
                )
                return None
            if record.family_id is None:
                logger.info("event=session_rejected reason=missing_refresh_family")
                return None
            try:
                family = await self._load_family(record.family_id)
            except SessionStoreUnavailable:
                # A revoked generation is definitive even when its old family cannot be read.
                if family_login and record.generation != await self.current_generation():
                    return None
                raise
            if family is None:
                logger.info("event=session_rejected reason=refresh_family_absent")
                return None
            if family_login and family.generation != record.generation:
                logger.info("event=session_rejected reason=refresh_family_generation_mismatch")
                return None
            if not await self._family_is_active(family):
                logger.info(
                    "event=session_rejected reason=refresh_family_inactive status=%s",
                    family.status,
                )
                return None
            # With the token's own expiry set aside, the family is all that vouches for it.
            if outlive_access_token and family.client_id != record.client_id:
                logger.info("event=session_rejected reason=refresh_family_client_mismatch")
                return None
        return record

    @staticmethod
    def _remote_failure_allows_stale(error: SessionStoreUnavailable) -> bool:
        cause: BaseException | None = error
        while cause is not None:
            if isinstance(cause, httpx.HTTPStatusError):
                return cause.response.status_code >= 500
            if isinstance(
                cause,
                (
                    httpx.TimeoutException,
                    httpx.NetworkError,
                    ConnectionError,
                    TimeoutError,
                ),
            ):
                return True
            cause = cause.__cause__
        return False

    def _cached_record_is_eligible(self, bearer: str, record: SessionRecord) -> bool:
        if (
            record.status != "active"
            or record.issuer != self.issuer
            or record.audience != self.audience
            or not self._identity_allowed(record.github_user_id)
        ):
            return False
        codec: SessionTokenCodec = self.codec
        if record.schema_version == _ACCESS_SCHEMA_VERSION:
            codec = self.access_codec
            if record.expires_at is None or float(self.clock()) >= record.expires_at:
                return False
            if record.family_id is None:
                return False
        return codec.verify(bearer, record.token_digest)

    async def validate(self, bearer: str, *, defer_cache: bool = False) -> SessionRecord | None:
        if self._validation_cache is None:
            return await self._validate_authoritatively(bearer)
        worker = _validation_cache_worker()
        epoch = worker.epoch
        bearer_is_parseable = (
            self.codec.parse(bearer) is not None
            or self.access_codec.parse(bearer) is not None
        )
        try:
            record = await self._validate_authoritatively(bearer)
        except SessionStoreUnavailable as error:
            if not self._remote_failure_allows_stale(error):
                raise
            stale_active = self._stale_grace_seconds > 0
            self._session_store_telemetry.remote_unavailable(stale_active=stale_active)
            if not stale_active:
                raise
            cached = await _validation_cache_io(self._validation_cache.get, bearer)
            if cached is None:
                raise
            age = float(self.clock()) - cached.validated_at
            if age < 0 or age > self._stale_grace_seconds:
                raise
            try:
                record = SessionRecord.from_dict(cached.claims)
            except ValueError:
                raise error from None
            if not self._cached_record_is_eligible(bearer, record):
                await _validation_cache_io(self._validation_cache.delete, bearer, invalidate=True)
                raise error
            count = self._session_store_telemetry.stale_served()
            logger.warning("event=session_stale_served count=%d", count)
            return record

        if bearer_is_parseable:
            self._session_store_telemetry.remote_ok()
        if record is None:
            await _validation_cache_io(self._validation_cache.delete, bearer, invalidate=True)
        elif worker.epoch == epoch:
            try:
                await _validation_cache_io(
                    self._validation_cache.upsert_digest,
                    self._validation_cache.token_digest(bearer),
                    record.to_dict(),
                    validated_at=float(self.clock()),
                    best_effort=True,
                    defer=defer_cache or _DEFER_CACHE.get(),
                    wait=False,
                )
            except (OSError, sqlite3.Error, ValueError):
                logger.warning("event=session_validation_cache_write_failed")
        return record

    async def _write_tombstone(self, record: SessionRecord, *, reason: str) -> SessionRecord:
        tombstone = replace(
            record,
            status="revoked",
            revoked_at=float(self.clock()),
            revocation_reason=reason,
        )
        await self._storage.put(
            record.session_id,
            tombstone.to_dict(),
            collection=self.sessions_collection,
        )
        if self._validation_cache is not None:
            await _validation_cache_io(self._validation_cache.delete_session, record.session_id, invalidate=True)
        return tombstone

    async def _revoke_family(self, family_id: str, *, reason: str) -> bool:
        if not family_id or not reason:
            raise ValueError("refresh family ID and revocation reason are required")
        family = await self._load_family(family_id)
        if family is None:
            return False
        if family.status == "revoked":
            if self._validation_cache is not None:
                await _validation_cache_io(self._validation_cache.delete_family, family_id, invalidate=True)
            return True
        tombstone = replace(
            family,
            status="revoked",
            revoked_at=float(self.clock()),
            revocation_reason=reason,
        )
        await self._storage.put(
            family.family_id,
            tombstone.to_dict(),
            collection=self.refresh_families_collection,
        )
        if self._validation_cache is not None:
            await _validation_cache_io(self._validation_cache.delete_family, family_id, invalidate=True)
        return True

    async def revoke_bearer(self, bearer: str, *, reason: str) -> bool:
        """Revoke a legacy session or an entire v2 access/refresh family."""
        if not reason:
            raise ValueError("revocation reason is required")
        parsed_refresh = self.refresh_codec.parse(bearer)
        if parsed_refresh is not None:
            revoked = await self._revoke_family(parsed_refresh.family_id, reason=reason)
            if self._validation_cache is not None:
                await _validation_cache_io(self._validation_cache.delete_family, parsed_refresh.family_id, invalidate=True)
            return revoked
        record = await self._load_session_for_bearer(bearer)
        if record is None:
            if self._validation_cache is not None:
                await _validation_cache_io(self._validation_cache.delete, bearer, invalidate=True)
            return False
        if record.family_id is not None:
            await self._revoke_family(record.family_id, reason=reason)
        if record.status != "revoked":
            await self._write_tombstone(record, reason=reason)
        if self._validation_cache is not None:
            await _validation_cache_io(self._validation_cache.delete, bearer, invalidate=True)
        return True

    async def tombstone(self, session_id: str, *, reason: str) -> bool:
        if not session_id or not reason:
            raise ValueError("session ID and revocation reason are required")
        raw = await self._storage.get(session_id, collection=self.sessions_collection)
        if raw is None:
            return False
        try:
            record = SessionRecord.from_dict(raw)
        except ValueError as error:
            raise SessionStoreUnavailable("session record is corrupt") from error
        if record.session_id != session_id:
            raise SessionStoreUnavailable(
                "session record does not match its authoritative storage key"
            )
        if record.status == "revoked":
            if self._validation_cache is not None:
                await _validation_cache_io(self._validation_cache.delete_session, session_id, invalidate=True)
            return True
        if record.family_id is not None:
            await self._revoke_family(record.family_id, reason=reason)
        await self._write_tombstone(record, reason=reason)
        return True

    async def delete_expiring(self, session_id: str, *, client_id: str) -> bool:
        """Delete an `issue_expiring` session of `client_id`, its family and its ledger entry, once it has ended.

        Without it, each short session would leave its records in the store for good. It returns False and deletes
        nothing while the session or its family is still active before its expiry.
        """
        raw = await self._storage.get(session_id, collection=self.sessions_collection)
        if raw is None:
            return False
        record = self._parse_record(raw, session_id)
        if record.client_id != client_id or record.family_id is None or record.expires_at is None:
            return False
        return await self._remove_expiring(
            _ExpiringEntry(client_id, session_id, record.family_id, record.expires_at)
        )

    async def sweep_expiring(self, client_id: str, *, limit: int) -> tuple[int, int]:
        """Remove up to `limit` ended `issue_expiring` sessions of `client_id`, oldest first.

        It lists the expiring-session ledger, which holds only sessions not yet removed, picks `client_id`'s ended
        entries by their keys and reads at most `limit` readable ones, so its cost stays constant. It removes what
        a killed run or a cut-short mint left behind. It returns how many it removed and how many unreadable
        entries or records it skipped: one bad value must not stop every later sweep.
        """
        now = float(self.clock())
        prefix = _ExpiringEntry.prefix(client_id)
        removed = attempted = skipped = 0
        for key in sorted(key for key in await self._storage.list_keys(collection=self.expiring_collection)
                          if key.startswith(prefix)):
            if attempted >= limit:
                break
            expiry = _ExpiringEntry.expiry_of(key)
            if expiry is None:
                skipped += 1
                continue
            if expiry > now:
                break
            try:
                raw = await self._storage.get(key, collection=self.expiring_collection)
                entry = None if raw is None else _ExpiringEntry.from_dict(raw)
            except (UnreadableRecord, ValueError):
                skipped += 1
                continue
            if entry is None:
                continue
            if entry.client_id != client_id or entry.key != key:
                skipped += 1
                continue
            try:
                removed += await self._remove_expiring(entry)
            except UnreadableRecord:
                # A readable entry over an undecryptable record would otherwise fail every later sweep, oldest first.
                # Not counted toward `limit`, as for a bad entry: counting it lets `limit` bad records stall the sweep.
                skipped += 1
                continue
            attempted += 1
        return removed, skipped

    def _parse_record(self, raw: Mapping[str, Any], session_id: str) -> SessionRecord:
        try:
            record = SessionRecord.from_dict(raw)
        except ValueError as error:
            raise UnreadableRecord("session record is corrupt") from error
        if record.session_id != session_id:
            raise UnreadableRecord("session record does not match its authoritative storage key")
        return record

    async def _remove_expiring(self, entry: _ExpiringEntry) -> bool:
        """Delete the entry's session and family when each is ended or absent, then the entry itself.

        A record of another client, or a durable session, under the entry's ids is left alone.
        """
        now = float(self.clock())
        raw = await self._storage.get(entry.session_id, collection=self.sessions_collection)
        record = None if raw is None else self._parse_record(raw, entry.session_id)
        ours = (
            record is not None
            and record.client_id == entry.client_id
            and record.schema_version == _ACCESS_SCHEMA_VERSION
            and record.family_id == entry.family_id
        )
        if ours and record.status != "revoked" and (record.expires_at is None or now < record.expires_at):
            return False
        family = await self._load_family(entry.family_id)
        family_ours = family is not None and family.client_id == entry.client_id
        if family_ours and family.status != "revoked" and (family.expires_at is None or now < family.expires_at):
            return False
        if ours:
            await self._storage.delete(entry.session_id, collection=self.sessions_collection)
        if family_ours:
            await self._storage.delete(entry.family_id, collection=self.refresh_families_collection)
        # The entry goes last: a removal cut short keeps it, so a later sweep finishes the job.
        await self._storage.delete(entry.key, collection=self.expiring_collection)
        return True

    async def list_sessions(self) -> list[SessionRecord]:
        keys = await self._storage.list_keys(collection=self.sessions_collection)
        records: list[SessionRecord] = []
        for key in keys:
            raw = await self._storage.get(key, collection=self.sessions_collection)
            if raw is None:
                continue
            try:
                record = SessionRecord.from_dict(raw)
            except ValueError as error:
                raise SessionStoreUnavailable("session record is corrupt") from error
            if record.session_id != key:
                raise SessionStoreUnavailable(
                    "session record does not match its authoritative storage key"
                )
            records.append(record)
        return sorted(records, key=lambda record: (record.issued_at, record.session_id))


def _request_verifier(origin: Any) -> tuple[SessionAuthority, str] | None:
    """The authority and bearer that verified this request's origin, if it carries them."""
    from . import local_ingress
    from .governance.principal import _verified_access_token

    grant = local_ingress.current_grant()
    if grant is not None and isinstance(grant.authority, SessionAuthority) and grant.origin_session == origin:
        return grant.authority, grant.bearer
    token = _verified_access_token()
    verifier = getattr(token, "_verifier", None)
    if not isinstance(verifier, SessionAuthority) or getattr(token, "origin_session", None) != origin:
        return None
    return verifier, token.token


def _configured_authority(
    client: Any, origin: Any, *, authoritative_only: bool = False,
) -> SessionAuthority | None:
    """The authority this deployment configures for a delegated origin, or None when it has none for it."""
    from . import local_ingress, server_auth

    if client.issuer == local_ingress.LOCAL_ISSUER:
        authority = server_auth.build_local_session_authority()
    else:
        base_url = os.environ.get("EVERMATTER_BASE_URL", "").strip().rstrip("/")
        if not base_url or client.issuer != base_url:
            return None
        authority = server_auth.build_session_authority(base_url=base_url, authoritative_only=authoritative_only)
    if client.issuer != authority.issuer or origin.audience != authority.audience:
        return None
    return authority


async def origin_session_active(who: Any) -> bool:
    """Revalidate origin facts through the authority that verified them.

    A live request revalidates its own bearer through the authority that
    verified it, with that authority's stale-grace cache. A delegated
    capability carries no bearer, so it rechecks the binding through the
    configured authority.
    """
    origin = who.origin_session
    if origin is None:
        return True
    client = who.client_binding
    if client is None:
        return False
    from . import cloud_cell

    if cloud_cell.is_cloud_issuer_family(who.issuer_family):
        # A Cloud cell has no session store; the gateway proves the login on each request.
        from . import cloud_origin

        return cloud_origin.matches(who)
    try:
        verified = _request_verifier(origin)
        if verified is not None:
            authority, bearer = verified
            record = await authority.validate(bearer, defer_cache=True)
            return (
                record is not None
                and client.issuer == authority.issuer
                and (record.session_id, record.generation, record.audience, record.client_id)
                == (origin.session_id, origin.generation, origin.audience, client.client_id)
            )
        authority = _configured_authority(client, origin, authoritative_only=True)
        if authority is None:
            return False
        return await authority.validate_binding(
            session_id=origin.session_id, generation=origin.generation, client_id=client.client_id,
        ) is not None
    except (RuntimeError, ValueError, OSError, SessionStoreUnavailable):
        return False


class OriginLogin(Enum):
    """What a background recheck finds of the login that began delegated work."""

    VALID = "valid"
    NOT_VALID = "not_valid"
    # The session store could not be read: nothing is known about the login, so the caller retries.
    UNREADABLE = "unreadable"


def origin_revalidates_in_background(who: Any) -> bool:
    """Whether the service can recheck this principal's origin with no live request.

    A Cloud cell's gateway proves the login on each request, and a principal with
    no origin (stdio, CLI, library) has none to recheck.
    """
    from . import cloud_cell

    return who.origin_session is not None and not cloud_cell.is_cloud_issuer_family(who.issuer_family)


async def origin_login_state(
    who: Any, *, require_owner: bool = False, outlive_access_token: bool = True,
) -> OriginLogin:
    """Recheck the login behind a delegated origin for work that outlives its access token.

    The origin session's own access-token expiry does not end it; its refresh family
    must be active instead (``SessionAuthority.revalidate_login``). Work that names no
    login passes ``outlive_access_token=False``, and the expiry ends it too. A Cloud
    cell's origin is rechecked as ``origin_session_active`` does.

    A store or cipher read failure, or an unusable state directory, is ``UNREADABLE``.
    Any other failure, such as no authority configured for the issuer, is ``NOT_VALID``:
    the service then has nothing that could vouch for the login.

    Personal owner delegation checks the current owner binding. The configured
    session store is read without initializing the optional stale cache, which
    no recheck of a binding reads.
    """
    origin = who.origin_session
    if origin is None:
        return OriginLogin.NOT_VALID if require_owner else OriginLogin.VALID
    client = who.client_binding
    if client is None:
        return OriginLogin.NOT_VALID
    from . import cloud_cell

    if cloud_cell.is_cloud_issuer_family(who.issuer_family):
        if require_owner:
            return OriginLogin.NOT_VALID
        from . import cloud_origin

        return OriginLogin.VALID if cloud_origin.matches(who) else OriginLogin.NOT_VALID

    owner = None
    if require_owner:
        from . import local_ingress
        from .governance import principal

        if not who.resolved or who.audience_id != principal.OWNER_AUDIENCE:
            return OriginLogin.NOT_VALID
        if client.issuer == local_ingress.LOCAL_ISSUER:
            if not who.local_owner or who.issuer_family != principal.LOCAL_INGRESS_ISSUER_FAMILY:
                return OriginLogin.NOT_VALID
        else:
            owner = principal.remote_owner_binding()
            if not who.remote_owner or owner is None or owner.issuer != client.issuer:
                return OriginLogin.NOT_VALID

    try:
        verified = None if require_owner else _request_verifier(origin)
        authority = (
            verified[0] if verified is not None
            else _configured_authority(client, origin, authoritative_only=True)
        )
        if authority is None or client.issuer != authority.issuer or origin.audience != authority.audience:
            return OriginLogin.NOT_VALID
        recheck = authority.revalidate_login if outlive_access_token else authority.validate_binding
        record = await recheck(
            session_id=origin.session_id, generation=origin.generation, client_id=client.client_id,
        )
    except (SessionStoreUnavailable, OSError):
        return OriginLogin.UNREADABLE
    except (RuntimeError, ValueError):
        return OriginLogin.NOT_VALID
    if record is None or (owner is not None and record.github_user_id != owner.user_id):
        return OriginLogin.NOT_VALID
    return OriginLogin.VALID


def origin_login_state_sync(
    who: Any, *, require_owner: bool = False, outlive_access_token: bool = True,
) -> OriginLogin:
    """``origin_login_state`` for a synchronous caller, retaining request evidence."""
    if who.origin_session is None:
        return OriginLogin.NOT_VALID if require_owner else OriginLogin.VALID
    return _sync_login_check(origin_login_state(
        who, require_owner=require_owner, outlive_access_token=outlive_access_token))


def background_login_state(who: Any) -> OriginLogin:
    """The login behind accepted work that runs with no request, such as an import batch or a queued save.

    Only the gateway vouches for a Cloud login, and only inside a request. Outside one, a
    Cloud principal rests on the login it was accepted under and holds only while this
    process serves its cell. A step that needs a live login calls ``origin_login_state``.
    """
    from . import cloud_cell
    from .governance import principal

    if not cloud_cell.is_cloud_issuer_family(who.issuer_family):
        return origin_login_state_sync(who) if origin_revalidates_in_background(who) else OriginLogin.VALID
    cell = who.issuer_family.removeprefix(cloud_cell.issuer_family(""))
    return OriginLogin.VALID if principal.cloud_owner_binding_matches(cell) else OriginLogin.NOT_VALID


def _sync_login_check(check):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(check)
    # Synchronous job ticks may run on an ASGI loop; retain its verified request context.
    context = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(context.run, asyncio.run, check).result()


def _receipt_family(family: str | None) -> str | None:
    return None if family is None else hashlib.sha256(family.encode()).hexdigest()


def current_receipt_family(who: Any) -> str | None:
    """Extract a login family only from the verifier that actually bound this request."""
    origin, client = who.origin_session, who.client_binding
    if origin is None or client is None:
        return None
    # Imported only for a bound login: local_ingress loads the MCP server stack, which the CLI must not pay for.
    from . import local_ingress
    from .governance.principal import _verified_access_token

    verifier = _request_verifier(origin)
    if verifier is None or verifier[0].issuer != client.issuer:
        return None
    grant = local_ingress.current_grant()
    if grant is not None and grant.origin_session == origin:
        return _receipt_family(grant.login_family) if grant.client_id == client.client_id else None
    token = _verified_access_token()
    if getattr(token, "client_id", None) != client.client_id:
        return None
    return _receipt_family(getattr(token, "_login_family", None))


async def _legacy_receipt_family(recorded: Any) -> tuple[OriginLogin, str | None]:
    origin, client = recorded.origin_session, recorded.client_binding
    if origin is None or client is None:
        return OriginLogin.NOT_VALID, None
    try:
        authority = _configured_authority(client, origin, authoritative_only=True)
        if authority is None:
            return OriginLogin.UNREADABLE, None
        previous = await authority._bound_record(
            session_id=origin.session_id, generation=origin.generation, client_id=client.client_id,
        )
    except (SessionStoreUnavailable, OSError, RuntimeError, ValueError):
        return OriginLogin.UNREADABLE, None
    if (
        previous is not None
        and previous.status == "active"
        and previous.issuer == authority.issuer
        and previous.audience == authority.audience
        and authority._identity_allowed(previous.github_user_id)
        and previous.schema_version == _ACCESS_SCHEMA_VERSION
    ):
        return OriginLogin.VALID, _receipt_family(previous.family_id)
    return OriginLogin.NOT_VALID, None


def legacy_receipt_family(recorded: Any) -> tuple[OriginLogin, str | None]:
    """Resolve one historical access identity from the configured issuer."""
    return _sync_login_check(_legacy_receipt_family(recorded))
