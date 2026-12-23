"""Turn an upload reply's `send` values into the request that the upload block makes for a small file.

A test that needs the request without a shell and a real curl posts it with httpx: the ticket as a bearer, the
file as the `file` part, and the lane fields that a ticket with a lane needs. `test_upload_block.py` runs the block
itself against a real server.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path


def send_request(send: dict, file: Path, *, lane: str | None = None, name: str | None = None) -> tuple[str, dict]:
    """The URL and the `httpx` post arguments for one request, from the reply's `send` and the file."""
    data = {"lane": lane, "hold": "1", "filename": name or file.name} if lane else {}
    # curl names the part after the file and guesses its type from the extension.
    media_type = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
    return send["url"], {
        "headers": {"Authorization": "Bearer " + send["ticket"]}, "data": data,
        "files": {"file": (file.name, file.read_bytes(), media_type)},
    }
