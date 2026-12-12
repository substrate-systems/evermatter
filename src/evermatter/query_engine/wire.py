"""The size of a result on the wire, shared by the query engine and the SQL worker process (stdlib only)."""

from __future__ import annotations

import json


def wire_bytes(value) -> int:
    """Bytes of ``value`` as REST and the CLI's JSON output serialize a result.

    Both use ``json.dumps(..., ensure_ascii=False)`` with spaced separators. MCP's
    compact UTF-8 JSON (FastMCP's pydantic serializer) is never larger, and no
    result transport escapes non-ASCII text. The CLI's human output re-indents a
    result with ``indent=2`` for reading; that display, like the envelope around a
    result, is outside the cap.
    """
    return len(json.dumps(value, ensure_ascii=False).encode())
