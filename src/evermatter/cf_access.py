"""Cloudflare Access JWT verification for the /upload route (optional).

Inert unless BOTH `EVERMATTER_CF_ACCESS_TEAM_DOMAIN` and `EVERMATTER_CF_ACCESS_AUD` are
set. When configured, a request carrying a `Cf-Access-Jwt-Assertion` header is
authorized — but ONLY after the JWT's signature is verified against the team's
JWKS and its audience (the Access application's AUD tag), issuer, and expiry all
check out. We never trust the plaintext `cf-access-authenticated-user-email`
header; a spoofable string is not a credential, a verified signature is.

This is what lets the browser upload form work behind Cloudflare Access without
pasting the bearer token — securely, unlike the header-trust approach that was
removed after the security review.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from threading import Condition, Thread
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool

log = logging.getLogger(__name__)

_JWKS_LIFESPAN = 300
_JWKS_REFRESH_COOLDOWN = 30
#: Shorter after a fetch that failed: until the next one, a set that has expired verifies no token.
_JWKS_RETRY_COOLDOWN = 5
#: How long a request waits for a fetch. After that the fetch counts as failed, whatever its thread still does.
_JWKS_FETCH_TIMEOUT = 10
#: One connection or one read. Shorter, so that a dead address of the provider leaves time for the next one.
_JWKS_SOCKET_TIMEOUT = 3
_JWKS_FETCHES = 3

ASSERTION_HEADER = "cf-access-jwt-assertion"
#: Checks of an assertion can wait for a fetch, so they have threads of their own and leave the shared ones free. A
#: check keeps its thread until it ends, also when its request is cancelled.
_CHECKS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="access-check")


async def in_thread(headers: Mapping[str, str], check: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """Run a check that may read the Access assertion of these headers, off the event loop."""
    if not headers.get(ASSERTION_HEADER):
        return await run_in_threadpool(check, *args, **kwargs)
    call = partial(copy_context().run, check, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(_CHECKS, call)


def make_jwks_client(team_domain: str):
    """PyJWKClient for the team's Access certs endpoint with bounded refreshes."""
    import jwt

    class AccessJWKClient(jwt.PyJWKClient):
        def __init__(self) -> None:
            super().__init__(
                f"https://{team_domain}/cdn-cgi/access/certs", cache_jwk_set=False, timeout=_JWKS_SOCKET_TIMEOUT,
            )
            self._changed = Condition()
            self._keys: list[jwt.PyJWK] = []
            self._cached_until = float("-inf")
            self._refresh_after = float("-inf")
            self._fetch = 0  # the number of the newest fetch
            self._fetch_kid = ""  # the key that it was started for
            self._fetch_ends = float("-inf")
            self._running = 0

        def get_signing_key(self, kid: str) -> jwt.PyJWK:
            with self._changed:
                now = monotonic()
                key = self.match_kid(self._keys, kid)
                if key is not None and now < self._cached_until:
                    return key
                if now >= self._fetch_ends:
                    if now < self._refresh_after or self._running >= _JWKS_FETCHES:
                        raise jwt.PyJWKClientError("No current signing key matches the token")
                    self._start_fetch(now, kid)
                elif now < self._cached_until and kid != self._fetch_kid:
                    # While the held set is good, only tokens of the key that the fetch was started for wait. Another
                    # one is refused at once, so that it keeps no thread from the tokens of the held keys.
                    raise jwt.PyJWKClientError("No current signing key matches the token")
                fetch = self._fetch
                self._changed.wait_for(
                    lambda: self._fetch != fetch or self._fetch_ends == float("-inf"),
                    timeout=max(0.0, self._fetch_ends - monotonic()),
                )
                key = self.match_kid(self._keys, kid)
                if key is None or monotonic() >= self._cached_until:
                    raise jwt.PyJWKClientError("No current signing key matches the token")
                return key

        def _start_fetch(self, now: float, kid: str) -> None:
            """Fetch in a thread of its own: no timeout of the library covers a whole fetch. The caller holds the lock."""
            Thread(target=self._run_fetch, args=(self._fetch + 1, now), name="access-keys", daemon=True).start()
            self._fetch += 1
            self._fetch_kid = kid
            self._running += 1
            if self._running == _JWKS_FETCHES:
                log.warning("%d fetches of the CF Access key set have not ended; no other starts until one does", self._running)
            self._fetch_ends = now + _JWKS_FETCH_TIMEOUT
            self._refresh_after = self._fetch_ends + _JWKS_RETRY_COOLDOWN

        def _run_fetch(self, fetch: int, started: float) -> None:
            keys = None
            try:
                keys = self.get_signing_keys()
            except Exception as error:  # noqa: BLE001 - without a set every token that waits is refused
                log.info("CF Access key set not fetched: %s", type(error).__name__)
            finally:
                with self._changed:
                    self._running -= 1
                    now = monotonic()
                    if fetch == self._fetch:  # else a newer one took its place
                        if keys is not None:
                            self._keys = keys
                            # From the start, so that an answer that comes late keeps no withdrawn key for longer.
                            self._cached_until = started + _JWKS_LIFESPAN
                        self._refresh_after = now + _JWKS_RETRY_COOLDOWN
                        if keys is not None and now < self._cached_until:  # no cooldown outlasts the set
                            self._refresh_after = min(now + _JWKS_REFRESH_COOLDOWN, self._cached_until)
                        self._fetch_ends = float("-inf")
                        self._changed.notify_all()

    return AccessJWKClient()


def verified_claims(
    token: str | None, *, jwks_client, team_domain: str, audience: str
) -> dict | None:
    """Return verified Access claims, or ``None`` when validation fails.

    Checks: RS256 signature against the team JWKS, `aud` == the configured AUD
    tag, `iss` == https://<team_domain>, and a live `exp`. Any failure → False
    (fail closed). `aud` and `iss` are REQUIRED — without the aud check, a token
    minted for any other Access app in the same team would otherwise pass.
    """
    if not token:
        return None
    import jwt

    try:
        signing_key = jwks_client.get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            signing_key,
            algorithms=["RS256"],
            audience=audience,
            issuer=f"https://{team_domain}",
            options={"require": ["exp", "iss", "aud"]},
        )
        return claims if isinstance(claims, dict) else None
    except Exception as e:  # noqa: BLE001 — any verification failure must deny
        log.info("CF Access JWT rejected: %s", type(e).__name__)
        return None


def _origin_of(address: str) -> tuple[str, str, int | None] | None:
    """The scheme, host and port of an address, None when it names no origin. A port left out is the scheme's own."""
    try:
        parts = urlsplit(address.strip().lower())
        port = parts.port
    except ValueError:
        return None
    if not parts.scheme or not parts.hostname:
        return None
    return parts.scheme, parts.hostname, port or {"http": 80, "https": 443}.get(parts.scheme)


def from_another_site(headers: Mapping[str, str]) -> bool:
    """Whether a browser says that a page of another site sent this request.

    A browser adds the Access assertion to every request for this service, whichever page asks, so the assertion
    counts only for a page of the service itself. `Sec-Fetch-Site` is the browser's own word on that. A browser that
    sends none sends `Origin`, which must be the service's public address. A request with neither header comes from
    no page.
    """
    site = headers.get("sec-fetch-site")
    if site is not None:
        return site.strip().lower() not in ("same-origin", "none")
    origin = headers.get("origin")
    if origin is None:
        return False
    asking = _origin_of(origin)
    return asking is None or asking != _origin_of(os.environ.get("EVERMATTER_BASE_URL", ""))


def verify(token: str | None, *, jwks_client, team_domain: str, audience: str) -> bool:
    """True iff `token` is a valid Cloudflare Access JWT for this application."""
    return (
        verified_claims(
            token,
            jwks_client=jwks_client,
            team_domain=team_domain,
            audience=audience,
        )
        is not None
    )
