"""Public app documents and keys that stay usable while their host is out of reach.

An app can name itself by the address of a public metadata document. FastMCP reads that
document, and the keys of an app that signs its requests, during the request itself. It
reports both kinds of failed read as an unknown client. An app that is told so deletes its
tokens and its registration, so one slow read would end a valid sign-in.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, fields
from typing import Any

from fastmcp.server.auth.cimd import (
    CIMDAssertionValidator,
    CIMDClientManager,
    CIMDDocument,
    CIMDFetcher,
    CIMDFetchError,
    CIMDValidationError,
    _CIMDCacheEntry,
    _CIMDCachePolicy,
)
from fastmcp.server.auth.providers.jwt import JWTVerifier
from fastmcp.server.auth.ssrf import SSRFError, SSRFFetchError, ssrf_safe_fetch_response
from typing_extensions import override

logger = logging.getLogger(__name__)

# How long an app's last valid document or keys stand in after their cache period ends,
# when their host cannot be reached.
KEEP_SECONDS = 24 * 3600
# How long one read may hold a request up while a kept copy can stand in. A request reads
# the document, and for an app that signs its requests also the keys.
REFRESH_WAIT_SECONDS = 3.0
# How long the kept copy answers at once after a failed read, so that the second look-up of
# the same request, and the requests right after it, do not wait again.
RETRY_SECONDS = 30.0

# A host that is busy, down or turns this service away says nothing about the app.
_PASSING_STATUS = re.compile(r"HTTP (?:401|403|408|425|429|451|5\d\d) fetching ")
_LASTING_FAILURE = re.compile(r"(?:HTTP \d+ fetching |Response too large)")
# With one of these, a host allows no use after the cache period without a new check.
# nosemgrep: ep-word-set -- the cache directives of RFC 9111: a closed HTTP protocol, not user vocabulary.
_CHECK_FIRST = frozenset({"no-store", "no-cache", "must-revalidate", "proxy-revalidate"})


class ClientDocumentUnavailable(RuntimeError):
    """What describes an app could not be read just now, and no copy is kept."""


def _out_of_reach(error: Exception) -> bool:
    """Whether a failed read says nothing about the app: a timeout, a lost connection, a busy host.

    A document that is gone, moved, too large or invalid is an answer about the app.
    """
    cause = error.__cause__
    if isinstance(cause, SSRFFetchError):
        message = str(cause)
        return _LASTING_FAILURE.match(message) is None or _PASSING_STATUS.match(message) is not None
    # A name that does not resolve and a name that leads to a private address must answer alike, or a
    # stranger could learn which internal names exist. Neither address is read.
    return isinstance(cause, SSRFError)


def _cache_directives(headers: Mapping[str, str]) -> frozenset[str]:
    control = next((value for name, value in headers.items() if name.lower() == "cache-control"), "")
    return frozenset(part.strip().lower() for part in control.split(",") if part.strip())


@dataclass
class _KeptEntry(_CIMDCacheEntry):
    """A cached document with what FastMCP's entry does not record."""

    #: The host allows no use after the cache period without a new check.
    expires_strictly: bool = False
    retry_at: float = 0.0


# The cache directives of the document that this task has just read; None while no answer has arrived.
_answer_directives: ContextVar[frozenset[str] | None] = ContextVar("client_document_directives", default=None)


class LastKnownDocumentFetcher(CIMDFetcher):
    """Reads app documents, and keeps the last valid one for a limited time while its host is out of reach."""

    def __init__(self, stored_record: Callable[[str], Awaitable[bool]]) -> None:
        super().__init__()
        # Whether an earlier release stored this app. FastMCP then uses that record until the first good read.
        self._stored_record = stored_record

    @override
    def _parse_cache_policy(self, headers: Mapping[str, str], now: float) -> _CIMDCachePolicy:
        _answer_directives.set(_cache_directives(headers))
        return super()._parse_cache_policy(headers, now)

    @override
    def _store_cache_entry(self, client_id_url: str, entry: _CIMDCacheEntry) -> None:
        directives = _answer_directives.get() or frozenset()
        strict = not directives.isdisjoint(_CHECK_FIRST)
        confirmed = self._cache.get(client_id_url)
        if not directives and isinstance(confirmed, _KeptEntry) and entry.doc is confirmed.doc:
            # "Not modified" without cache directives keeps the rules of the copy it confirms.
            strict = confirmed.expires_strictly
        values = {field.name: getattr(entry, field.name) for field in fields(_CIMDCacheEntry)}
        super()._store_cache_entry(client_id_url, _KeptEntry(**values, expires_strictly=strict))

    def _kept(self, client_id_url: str, now: float) -> _KeptEntry | None:
        entry = self._cache.get(client_id_url)
        if (
            not isinstance(entry, _KeptEntry)
            or entry.expires_strictly
            or now >= entry.expires_at + KEEP_SECONDS
        ):
            return None
        return entry

    @override
    async def fetch(self, client_id_url: str) -> CIMDDocument:
        now = time.time()
        kept = self._kept(client_id_url, now)
        if kept is not None and now < kept.retry_at:
            return kept.doc
        _answer_directives.set(None)
        try:
            async with asyncio.timeout(REFRESH_WAIT_SECONDS if kept is not None else None):
                return await super().fetch(client_id_url)
        except TimeoutError as error:
            failure: Exception = error
        except (UnicodeDecodeError, RecursionError) as error:
            self._remove_cache_entry(client_id_url)
            raise CIMDValidationError("CIMD document is not valid JSON") from error
        except (CIMDFetchError, CIMDValidationError) as error:
            if not _out_of_reach(error):
                self._remove_cache_entry(client_id_url)
                raise
            failure = error
        if _answer_directives.get() is not None:
            # A newer document arrived; only the look-up of its key host failed or took too long. An older
            # copy must not overrule it, and without one the next read may take its time.
            self._remove_cache_entry(client_id_url)
            logger.warning("event=client_document outcome=key_host_unavailable")
            raise ClientDocumentUnavailable("the app's key host cannot be looked up") from failure
        if kept is not None:
            kept.retry_at = time.time() + RETRY_SECONDS
            logger.warning(
                "event=client_document outcome=kept_copy_used past_cache_seconds=%d",
                max(0, now - kept.expires_at),
            )
            return kept.doc
        if await self._stored_record(client_id_url):
            logger.warning("event=client_document outcome=stored_record_used")
            raise CIMDFetchError("the app's document cannot be read") from failure
        logger.warning("event=client_document outcome=unavailable")
        raise ClientDocumentUnavailable("the app's document cannot be read") from failure


class LastKnownKeysVerifier(JWTVerifier):
    """Checks an app's signature, with its last known keys for a limited time while their host is out of reach."""

    _retry_at = 0.0
    #: The host allows no use of the keys after their cache period without a new check.
    _expires_strictly = False

    @override
    async def _fetch_jwks(self) -> dict[str, Any]:
        """FastMCP's own read, which also takes in the host's cache rules."""
        assert self.jwks_uri is not None
        response = await ssrf_safe_fetch_response(
            self.jwks_uri,
            max_size=65536,
            timeout=10.0,
            overall_timeout=30.0,
            allowed_status_codes={200},
        )
        try:
            keys = json.loads(response.content)
        except (ValueError, RecursionError) as error:
            self._jwks_cache = {}
            raise ValueError("the keys are not valid JSON") from error
        self._expires_strictly = not _cache_directives(response.headers).isdisjoint(_CHECK_FIRST)
        return keys

    def _kept_key(self, kid: str | None, now: float) -> str | None:
        kept_for = self._cache_ttl + (0 if self._expires_strictly else KEEP_SECONDS)
        if now >= self._jwks_cache_time + kept_for:
            return None
        if kid:
            return self._jwks_cache.get(kid)
        return next(iter(self._jwks_cache.values())) if len(self._jwks_cache) == 1 else None

    @override
    async def _get_jwks_key(self, kid: str | None) -> str:
        now = time.time()
        kept = self._kept_key(kid, now)
        if kept is not None and now < self._retry_at:
            return kept
        try:
            async with asyncio.timeout(REFRESH_WAIT_SECONDS if kept is not None else None):
                return await super()._get_jwks_key(kid)
        except TimeoutError as error:
            failure: Exception = error
        except ValueError as error:
            if not _out_of_reach(error):
                if isinstance(error.__cause__, SSRFFetchError):
                    self._jwks_cache = {}
                raise
            failure = error
        if kept is None:
            logger.warning("event=client_keys outcome=unavailable")
            raise ClientDocumentUnavailable("the app's keys cannot be read") from failure
        self._retry_at = time.time() + RETRY_SECONDS
        logger.warning("event=client_keys outcome=kept_copy_used")
        return kept


class LastKnownKeysAssertionValidator(CIMDAssertionValidator):
    """FastMCP's check of signed app requests, on verifiers that keep the last known keys."""

    @override
    async def validate_assertion(
        self, assertion: str, client_id: str, token_endpoint: str, cimd_doc: CIMDDocument
    ) -> bool:
        if cimd_doc.jwks_uri:
            address = str(cimd_doc.jwks_uri)
            # FastMCP's own key for the verifier that it would otherwise build here.
            key = f"{address}|{client_id}|{token_endpoint}"
            if key not in self._verifier_cache:
                while len(self._verifier_cache) >= self._verifier_cache_max_size:
                    del self._verifier_cache[next(iter(self._verifier_cache))]
                self._verifier_cache[key] = LastKnownKeysVerifier(
                    jwks_uri=address, issuer=client_id, audience=token_endpoint, ssrf_safe=True
                )
        return await super().validate_assertion(assertion, client_id, token_endpoint, cimd_doc)


def keep_last_known(manager: CIMDClientManager, stored_record: Callable[[str], Awaitable[bool]]) -> None:
    """Make FastMCP's manager read app documents and keys through the two readers above."""
    manager._fetcher = LastKnownDocumentFetcher(stored_record)
    manager._assertion_validator = LastKnownKeysAssertionValidator()
