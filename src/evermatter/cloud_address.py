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


def moved(url: str) -> str:
    """``url`` with the legacy Cloud address replaced by the current one; any other URL as given."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return url
    return MCP_URL if host is not None and host == urlsplit(LEGACY_MCP_URL).hostname else url
