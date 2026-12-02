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
SCOPES = ["exomem:read", "exomem:write"]
#: The service's RFC 7009 revocation route, under the origin of its MCP endpoint.
REVOKE_PATH = "/revoke"
_REVOKE_TIMEOUT_SECONDS = 20


class SignInError(Exception):
    """A closed, content-free refusal that names what the person changes."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def registered_service_url(*, project_dir: Path | None = None) -> str:
    """The MCP URL that an agent client's Evermatter registration holds, or a refusal that names `--service`."""
    where = project_dir or Path.cwd()
    entries: list[dict] = []
    try:
        entries += [
            entry
            for _key, entry in client_config.claude_registrations(
                config_path=client_config.default_claude_config_path(dict(os.environ)),
                project_dir=where,
            ).values()
        ]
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
        "no Evermatter service address is registered in your agent client; "
        "pass --service with your service's MCP URL",
    )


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
    if tokens is not None and client is not None:
        parts = urlsplit(mcp_url)
        revoke = urlunsplit((parts.scheme, parts.netloc, REVOKE_PATH, "", ""))
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=_REVOKE_TIMEOUT_SECONDS,
                trust_env=False,
                follow_redirects=False,
            ) as http:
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
    return "Signed out: the token is revoked and the sign-in file is deleted."
