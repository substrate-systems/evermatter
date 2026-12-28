"""What the server answers to a save that names a file, for every test of a hook that reads such an answer.

The reply comes from the server's own builder, so a test cannot model a shape that the server does not send.
"""

from __future__ import annotations

from evermatter import upload_handoff

URL = "https://memory.example/upload"


def ticket(status: str, *, url: str = URL, credential: str = "t") -> dict:
    """The reply of `save_source` or `save_evidence` with `upload`: the file is not sent yet."""
    return upload_handoff._bound_reply("source", url, "tides.md", status, 1, 600, credential=credential, cloud=False)


def saved(status: str) -> dict:
    """What the upload block prints after the server kept the file of the ticket `status`."""
    return {"outcome": "Saved Tides.", "diagnostics": {
        "status": status, "page": "Knowledge Base/Sources/tides.md",
        "ref": "evermatter://memory/00000000-0000-4000-8000-000000000001"}}
