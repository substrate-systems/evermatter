"""The answer to a tool call that is larger than one HTTP request may be.

The MCP library refuses such a request before any tool sees it, with the plain text "Request body too large". A client
shows that as a failed connection, or as an error without a reason. This layer keeps the library's decision and says
what it means: nothing ran, and how the same content gets in.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE as MAX_REQUEST_BYTES

#: JSON-RPC's own code for a request that the server does not take.
INVALID_REQUEST = -32600

REFUSAL = (
    f"Nothing ran and nothing was saved: this call is larger than the {MAX_REQUEST_BYTES // 1024**2} MiB that one call may"
    " hold. Put the long text, such as a transcription, in a file of its own, send that file with upload_files, and"
    " repeat the call without the text."
)


class ClearOversizeMiddleware:
    """Replace the library's bare 413 on the MCP path with a JSON-RPC error that names the way on."""

    def __init__(self, app: Any, *, mcp_path: str) -> None:
        self.app = app
        self.mcp_path = mcp_path.rstrip("/") or "/"

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        path = str(scope.get("path") or "").rstrip("/") or "/"
        if scope.get("type") != "http" or scope.get("method") != "POST" or path != self.mcp_path:
            await self.app(scope, receive, send)
            return
        refused = False

        async def answer(message: dict[str, Any]) -> None:
            nonlocal refused
            if message["type"] == "http.response.start" and message["status"] == 413:
                refused = True
                body = json.dumps({
                    "jsonrpc": "2.0", "id": None, "error": {"code": INVALID_REQUEST, "message": REFUSAL},
                }).encode()
                await send({
                    "type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
                })
                await send({"type": "http.response.body", "body": body, "more_body": False})
            elif not refused:
                await send(message)

        await self.app(scope, receive, answer)
