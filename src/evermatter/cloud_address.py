"""Where Evermatter Cloud answers MCP requests, defined once and cheap to import.

`cloud_import_client` and `evermatter setup --migrate` both need the address, and the first loads
the MCP client stack, so the definition lives here.
"""

from __future__ import annotations

from urllib.parse import urlsplit

#: The address the Cloud plugin used before Release C2 moved it. Registrations made before the move
#: still point here, so `moved` rewrites them.
LEGACY_MCP_URL = "https://exomem.substratesystems.io/mcp"
#: The current Cloud MCP address: the `resource` of the Cloud plugin definition, which
#: `tests/test_cloud_import_client.py` compares.
MCP_URL = "https://mcp.evermatter.ai/mcp"

#: The Cloud API origins before and after the domain move. Requests go to the new one; state files
#: keep the old spelling so checkpoints and kept keys written before the move still match.
LEGACY_API_ORIGIN = "https://substratesystems.io"
PRODUCTION_API_ORIGIN = "https://evermatter.ai"
#: Home: where a person signs in to their Cloud account, and connects a source account.
HOME_URL = f"{PRODUCTION_API_ORIGIN}/home"


def moved(url: str) -> str:
    """``url`` with the legacy Cloud address replaced by the current one; any other URL as given."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return url
    return MCP_URL if host is not None and host == urlsplit(LEGACY_MCP_URL).hostname else url


def stored_api_origin(url: str) -> str:
    """``url`` as a state-file identity: either production origin reads as the legacy one."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return url
    if host in {urlsplit(origin).hostname for origin in (LEGACY_API_ORIGIN, PRODUCTION_API_ORIGIN)}:
        return LEGACY_API_ORIGIN
    return url
