"""This deployment's session settings, and the local door's session authority, read without the server.

It holds the signing root, the session storage, the allowed account, the owner identity of a local session, and the
local door's issuer, audience and scopes. It imports no server, vault or governance code, so `evermatter agenda`
can open its own local session in a process that binds no vault. `server_auth` builds both authorities from these
same settings.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import urlsplit

from .auth_sessions import SessionAuthority, SessionIdentity
from .remote_oauth_storage import configured_storage_url

#: The local door's issuer and audience. Neither can be a public base URL, so
#: the public authority refuses every local session and vice versa.
# Protocol strings that stay `exomem` (D0): issued tokens and registered clients carry them.
LOCAL_ISSUER = "urn:exomem:local-ingress"
LOCAL_AUDIENCE = "urn:exomem:local-ingress/mcp"
LOCAL_SCOPES = ("exomem:read", "exomem:write")


def required_signing_root() -> str:
    signing_root = os.environ.get("EVERMATTER_JWT_SIGNING_KEY", "").strip()
    if not signing_root:
        raise RuntimeError("EVERMATTER_JWT_SIGNING_KEY is required for durable OAuth sessions")
    return signing_root


def shared_storage_settings() -> tuple[str, str, str, float] | None:
    """The shared session storage's URL, namespace, token and timeout, or None for local storage."""
    storage_url = configured_storage_url()
    if not storage_url:
        return None
    namespace = (
        os.environ.get("EVERMATTER_OAUTH_STORAGE_NAMESPACE", "").strip()
        or os.environ.get("EVERMATTER_WRITER_LEASE_VAULT_ID", "").strip()
    )
    if not namespace:
        raise RuntimeError(
            "EVERMATTER_OAUTH_STORAGE_NAMESPACE or EVERMATTER_WRITER_LEASE_VAULT_ID "
            "is required for shared OAuth storage"
        )
    storage_token = os.environ.get("EVERMATTER_OAUTH_STORAGE_TOKEN", "").strip()
    if not storage_token:
        raise RuntimeError(
            "EVERMATTER_OAUTH_STORAGE_TOKEN is required for shared OAuth storage"
        )
    timeout = float(os.environ.get("EVERMATTER_OAUTH_STORAGE_TIMEOUT", "5"))
    return storage_url, namespace, storage_token, timeout


def storage_identity(settings: Mapping[str, str]) -> tuple[str, str]:
    """The shared storage that `settings` select, as its URL and namespace; the URL is "" for local storage."""
    url, namespace, vault_id = (
        str(settings.get(name) or "").strip()
        for name in (
            "EVERMATTER_OAUTH_STORAGE_URL", "EVERMATTER_OAUTH_STORAGE_NAMESPACE", "EVERMATTER_WRITER_LEASE_VAULT_ID",
        )
    )
    return url, (namespace or vault_id) if url else ""


def session_store_name() -> str:
    """The session store in force, for a person: a folder, or the shared storage's host and namespace.

    A storage URL can hold a user name, a password or a query, so only its host is given.
    """
    url, namespace = storage_identity(os.environ)
    if url:
        try:
            host = urlsplit(url).hostname
        except ValueError:
            host = None
        return f"shared storage at {host or 'the configured address'}, namespace {namespace or '(none)'}"
    from fastmcp import settings

    return str(Path(os.path.abspath(settings.home)) / "oauth-sessions")


def allowed_github_user_id() -> int | None:
    """The account allowed to sign in, or None when none is configured."""
    try:
        value = int(os.environ.get("EVERMATTER_GITHUB_USER_ID", "").strip())
    except ValueError:
        return None
    return value if value > 0 else None


def local_owner_identity() -> SessionIdentity:
    """The owner identity a local session is issued for.

    The configured sign-in account, so the allowed-account recheck applies to
    local sessions exactly as it does to remote ones.
    """
    raw_id = os.environ.get("EVERMATTER_GITHUB_USER_ID", "").strip()
    login = os.environ.get("EVERMATTER_GITHUB_USERNAME", "").strip()
    if not raw_id.isascii() or not raw_id.isdigit() or not login:
        raise ValueError(
            "a local session needs EVERMATTER_GITHUB_USER_ID and EVERMATTER_GITHUB_USERNAME "
            "(the owner identity)"
        )
    return SessionIdentity(github_user_id=int(raw_id), github_login=login)


def build_local_session_authority(
    *, shared_storage: Callable[[], tuple[str, str, str, float] | None] = shared_storage_settings,
) -> SessionAuthority:
    """The local-ingress session authority: the same store, a separate audience.

    Same signing root, storage and allowed account as the public authority, so
    `evermatter auth sessions`, `revoke <id>` and `revoke --all` cover local
    sessions too. Only the issuer and audience differ, which is what makes each
    authority refuse the other's sessions.

    `server_auth` passes a `shared_storage` that also checks the writer-lease settings. That check imports vault
    code, so the lean default skips it; a lease setting the service refuses leaves no service to answer anyway.
    """
    signing_root = required_signing_root()
    allowed = allowed_github_user_id()
    shared = shared_storage()
    if shared is not None:
        storage_url, namespace, storage_token, timeout = shared
        return SessionAuthority.remote(
            url=storage_url,
            namespace=namespace,
            storage_token=storage_token,
            signing_root=signing_root,
            issuer=LOCAL_ISSUER,
            audience=LOCAL_AUDIENCE,
            timeout=timeout,
            allowed_github_user_id=allowed,
        )

    from fastmcp import settings

    return SessionAuthority.local(
        directory=settings.home / "oauth-sessions",
        signing_root=signing_root,
        issuer=LOCAL_ISSUER,
        audience=LOCAL_AUDIENCE,
        allowed_github_user_id=allowed,
    )
