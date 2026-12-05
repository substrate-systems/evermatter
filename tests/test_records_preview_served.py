"""The import preview without a collection on a vault that its running service serves (start-records-from-saved-files).

A store vault commits and reads its collections on the service's store thread, which `runtime.route_with_proof` picks
per request. `served_call` goes through that route, as an MCP client's call does; a test that binds its own writer never
reaches it.
"""

from __future__ import annotations

from pathlib import Path

from test_collection_store_service import call as served_call
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name

EXPORT = "id,name,fee\n" + "".join(f"{n},Member {n},{n % 3}\n" for n in range(101, 113))


def saved(root: Path, name: str, content: str) -> str:
    """A saved export under Evidence, where the importer reads a preserved file."""
    path = f"Knowledge Base/Evidence/club/{name}"
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return path


def preview(root: Path, source_ref: str, **request) -> dict:
    return served_call(root, "record_memory", action="import",
                       import_request={"mode": "preview", "source_ref": source_ref, **request})


def test_a_preview_without_a_collection_drafts_the_create_on_a_served_store_vault(service):
    reply = preview(service.root, saved(service.root, "members.csv", EXPORT))

    assert reply["rows"]["total"] == 12
    assert reply["draft"]["operation"] == "create" and reply["draft"]["key"]["field"] == "id"
