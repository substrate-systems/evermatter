"""How the `evermatter` command line signs in to a personal service, and signs out again.

The command line is an ordinary OAuth MCP client of the service: it registers itself with a loopback redirect,
asks for `exomem:read exomem:write` (never `offline_access`) and keeps its token in a private file, so a person
signs in once. `sign_out` revokes that token at the service and then deletes the file.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastmcp.client.auth import OAuth
from fastmcp.client.auth.oauth import TokenStorageAdapter
from key_value.aio.stores.filetree import (
    FileTreeStore,
    FileTreeV1CollectionSanitizationStrategy,
    FileTreeV1KeySanitizationStrategy,
)

from . import client_config
from .state_paths import state_store_root

#: The scopes the service defines for a client (`session_oauth.OAUTH_RESOURCE_SCOPES`); none is narrower than a write.
SCOPES = ["exomem:read", "exomem:write"]  # protocol strings that stay (D0): the server's registered scope names
#: Where the service publishes its OAuth metadata (RFC 8414), under the origin of its MCP endpoint.
METADATA_PATH = "/.well-known/oauth-authorization-server"
_REVOKE_TIMEOUT_SECONDS = 20


class SignInError(Exception):
    """A closed, content-free refusal that names what the person changes."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def registered_service_url(*, project_dir: Path | None = None) -> str:
    """The MCP URL from the person's own agent-client registration, or a refusal that names `--service`.

    Only files the person's user account owns are read: Claude's user file (its user scope, and the local scope it
    keeps there for this folder) and Codex's config. A folder's own `.mcp.json` is never read, because a repository
    could name its own host there and receive the media this command fetches with the person's login.
    """
    where = project_dir or Path.cwd()
    entries: list[dict] = []
    try:
        user_config = client_config.read_json_object(
            client_config.default_claude_config_path(dict(os.environ))
        )
        for servers in (
            client_config.project_entry(user_config, where).get("mcpServers"),
            user_config.get("mcpServers"),
        ):
            if (server := client_config.server_entry(servers)) is not None:
                entries.append(server[1])
        codex = client_config.codex_mcp_entry(client_config.codex_config_path())
        if codex is not None:
            entries.append(codex[1])
    except ValueError:
        pass  # an unreadable client file is not a registration; the refusal below names the flag
    for entry in entries:
        url = entry.get("url")
        if isinstance(url, str):
            try:
                return client_config.normalize_mcp_url(url)
            except ValueError:
                continue
    raise SignInError(
        "SERVICE_UNKNOWN",
        "no Evermatter service address is registered in your own agent client settings; "
        "pass --service with your service's MCP URL",
    )


async def _revocation_endpoint(http: httpx.AsyncClient, mcp_url: str) -> str:
    """The service's own `revocation_endpoint`, read from its OAuth metadata. A refusal names why none can be used."""
    parts = urlsplit(mcp_url)
    metadata_url = urlunsplit((parts.scheme, parts.netloc, METADATA_PATH, "", ""))
    kept = "your sign-in file is kept; the token stays valid until it is revoked"
    response = await http.get(metadata_url)
    try:
        endpoint = (
            response.json().get("revocation_endpoint") if response.status_code == 200 else None
        )
    except (ValueError, AttributeError):
        endpoint = None
    if not isinstance(endpoint, str) or not endpoint:
        raise SignInError(
            "REVOCATION_UNAVAILABLE", f"the service publishes no revocation endpoint; {kept}"
        )
    # The token is sent only to the service the person signed in to, never to a host its metadata names.
    if urlsplit(endpoint).netloc != parts.netloc:
        raise SignInError(
            "REVOCATION_UNAVAILABLE",
            f"the service's revocation endpoint is on another host, which this command does not send a token to; {kept}",
        )
    return endpoint


def _directory(mcp_url: str) -> Path:
    # One folder per service, so signing in to a second service never replaces the first one's token.
    return state_store_root() / "cli-sign-in" / hashlib.sha256(mcp_url.encode()).hexdigest()[:16]


def _store(mcp_url: str) -> FileTreeStore:
    """The token store of one service: a 0700 folder holding 0600 files."""
    directory = _directory(mcp_url)
    directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    # The adapter keys by the service URL, whose slashes would otherwise become folders the store never creates.
    return FileTreeStore(
        data_directory=directory,
        key_sanitization_strategy=FileTreeV1KeySanitizationStrategy(directory),
        collection_sanitization_strategy=FileTreeV1CollectionSanitizationStrategy(directory),
    )


def oauth(mcp_url: str) -> OAuth:
    """The OAuth setup of every `evermatter` command that calls a personal service; it registers a loopback redirect."""
    mcp_url = client_config.normalize_mcp_url(mcp_url)
    return OAuth(
        mcp_url=mcp_url,
        client_name="Evermatter CLI",
        scopes=SCOPES,
        token_storage=_store(mcp_url),
        callback_host="127.0.0.1",
        callback_port=None,
    )


async def sign_out(mcp_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> str:
    """Revoke this command line's token at the service, then delete its token file. Returns one line for the person.

    The file stays when the service cannot confirm the revocation, so the person can run the command again.
    """
    mcp_url = client_config.normalize_mcp_url(mcp_url)
    directory = _directory(mcp_url)
    if not directory.is_dir():
        return "Not signed in to this service."
    stored = TokenStorageAdapter(async_key_value=_store(mcp_url), server_url=mcp_url.rstrip("/"))
    tokens = await stored.get_tokens()
    client = await stored.get_client_info()
    if tokens is not None and client is None:
        raise SignInError(
            "REVOCATION_UNAVAILABLE",
            "the stored sign-in has no client registration to revoke it with; your sign-in file is kept",
        )
    if tokens is not None and client is not None:
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=_REVOKE_TIMEOUT_SECONDS,
                trust_env=False,
                follow_redirects=False,
            ) as http:
                revoke = await _revocation_endpoint(http, mcp_url)
                # Both tokens go: the access token is the live credential, and a refresh token would mint another.
                for token in filter(None, (tokens.access_token, tokens.refresh_token)):
                    response = await http.post(
                        revoke,
                        data={
                            "token": token,
                            "client_id": client.client_id,
                            "client_secret": client.client_secret or "",
                        },
                    )
                    if response.status_code != 200:
                        raise SignInError(
                            "REVOKE_REFUSED",
                            "the service refused to revoke the token; "
                            "your sign-in file is kept. Run the command again",
                        )
        except httpx.HTTPError as error:
            raise SignInError(
                "SERVICE_UNREACHABLE",
                "the service could not be reached to revoke the token; "
                "your sign-in file is kept. Run the command again",
            ) from error
    for path in sorted(directory.rglob("*"), reverse=True):
        path.unlink() if path.is_file() or path.is_symlink() else path.rmdir()
    directory.rmdir()
    if tokens is None:
        return "Signed out: the sign-in file held no token and is deleted."
    return "Signed out: the service confirmed the revocation and the sign-in file is deleted."
