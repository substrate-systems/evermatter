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

import logging
import os
from collections.abc import Mapping
from urllib.parse import urlsplit

log = logging.getLogger(__name__)


def make_jwks_client(team_domain: str):
    """PyJWKClient for the team's Access certs endpoint (caches keys after first fetch)."""
    import jwt

    return jwt.PyJWKClient(f"https://{team_domain}/cdn-cgi/access/certs")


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
