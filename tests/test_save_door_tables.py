"""Every door that saves a data file names its tables in the reply the agent reads (start-records-from-saved-files D1).

Each case saves one invented CSV export through an MCP tool, as an agent's client sends it, and reads the reply after
the server's own projection. A reply built inside the server but dropped by that projection never reaches the agent.
"""

from __future__ import annotations

import asyncio
import io
import json

import pytest
from test_write_intake_files import _local_session

from evermatter import held_uploads
from evermatter import server as server_module
from evermatter.governance.principal import local_owner_principal, request_scope

EXPORT = b"id,name,size\n" + b"".join(b"%d,alder %d,%d\n" % (n, n, n % 4) for n in range(1, 13))


@pytest.fixture
def mcp(vault, monkeypatch):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
    return server_module.build_server(require_auth=False)


def call(mcp, tool: str, arguments: dict) -> dict:
    """One tool call from a verified local client session, which holds the uploads it names."""
    with _local_session("session-a"), request_scope(local_owner_principal(surface="mcp")):
        result = asyncio.run(mcp.call_tool(tool, arguments, run_middleware=True))
    return result.structured_content or json.loads(result.content[0].text)


def held(vault, lane: str, name: str, data: bytes = EXPORT) -> dict:
    """An uploaded export held for the save that names it, as `upload_files` with `hold` leaves one."""
    with _local_session("session-a"):
        return held_uploads.hold(vault, io.BytesIO(data), lane=lane, filename=name, content_type="text/csv",
                                 max_bytes=1024 * 1024)["file"]


def one_table(tables: dict) -> tuple:
    [table] = tables["listed"]
    return table["rows_path"], table["rows"]


def test_a_source_saved_from_a_held_file_names_its_table(vault, mcp):
    reply = call(mcp, "save_source", {"title": "Loans export", "source_kind": "dataset",
                                      "files": [held(vault, "source", "loans.csv")], "why": "the person's export"})
    [row] = reply["files"]
    assert one_table(row["tables"]) == (None, 12)


def test_a_source_whose_original_is_pooled_names_its_table(vault, mcp, monkeypatch):
    """A vault that keeps originals in its shared pool holds no file at the Source's path, so the door reads the stage."""
    import os

    from evermatter import artifact_lifecycle, original_pool

    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(vault)
    loans = json.dumps({"loans": [{"id": n, "title": f"Book {n}"} for n in range(12)]}).encode()
    reply = call(mcp, "save_source", {"title": "Loans export", "source_kind": "dataset",
                                      "files": [held(vault, "source", "loans.json", loans)], "why": "the person's export"})
    [row] = reply["files"]
    assert not os.path.lexists(vault / row["stored_path"])
    assert one_table(row["tables"]) == ("loans[]", 12)


def test_evidence_saved_from_a_held_file_names_its_table(vault, mcp):
    reply = call(mcp, "save_evidence", {"scope": "Library", "category": "exports",
                                        "files": [held(vault, "evidence", "loans.csv")]})
    [row] = reply["files"]
    assert one_table(row["tables"]) == (None, 12)


def test_evidence_saved_from_text_with_a_data_file_name_names_its_table(vault, mcp):
    reply = call(mcp, "save_evidence", {"scope": "Library", "category": "exports", "name": "loans.csv",
                                        "text": EXPORT.decode()})
    assert one_table(reply["tables"]) == (None, 12)


def test_a_source_sent_to_the_upload_route_names_its_table(vault):
    """The receipt of a direct or resumable Source upload, which `evermatter attach` hands back to the agent."""
    from evermatter import add, schema, server_transfer

    with request_scope(local_owner_principal(surface="mcp")):
        receipt = server_transfer._capture_source_under_guard(  # noqa: SLF001 - the upload route's own commit
            vault, schema.load_source_schema(vault), title="Loans export", filename="loans.csv",
            stream=io.BytesIO(EXPORT), content_type="text/csv", source_type="dataset", domain=None, add_module=add,
            max_bytes=1024 * 1024,
        )
    assert one_table(receipt["tables"]) == (None, 12)


def test_a_finished_filing_run_names_the_tables_of_its_files(vault, mcp):
    from test_adoption_paging import _stage

    staged = _stage(vault, {"exports/loans.csv": EXPORT})
    reply = call(mcp, "manage_memory", {"operation": "imports.file", "arguments": {"path": staged}})
    for _ in range(20):
        if reply.get("filing") != "working":
            break
        reply = call(mcp, "manage_memory", {"operation": "imports.file",
                                            "arguments": {"path": staged, "continuation": reply["continuation"]}})
    assert reply.get("filing") == "done", reply
    [entry] = reply["tables"]["files"]
    assert one_table(entry) == (None, 12)


def test_a_source_saved_as_pasted_table_text_names_its_table(vault, mcp):
    """Defect: a person pasted a CSV, the agent saved it as text, and the reply never said it held a table."""
    reply = call(mcp, "save_source", {"title": "Loans export", "source_kind": "dataset",
                                      "content": EXPORT.decode(), "why": "the person's export"})
    assert reply["tables"]["text"].startswith("This text holds a table of 12 rows")


def test_a_source_saved_as_prose_names_no_table(vault, mcp):
    reply = call(mcp, "save_source", {"title": "Club notice", "source_kind": "dataset", "why": "the person's notice",
                                      "content": "Dear members, the hall opens at nine.\nBring cups, plates, and a chair."})
    assert "tables" not in reply


def test_a_source_handed_over_by_the_client_names_its_table(vault, mcp, tmp_path, monkeypatch):
    """Defect: a file that the person handed to the client, saved as a Source through its handle, named no table."""
    import hashlib

    from evermatter import client_artifacts

    def staged(file, _budget, **_kwargs):
        path = tmp_path / "handed-over.csv"
        path.write_bytes(EXPORT)
        return client_artifacts.StagedArtifact(file_id=file["file_id"], path=path, size=len(EXPORT),
                                               sha256=hashlib.sha256(EXPORT).hexdigest(), content_type="text/csv",
                                               filename="loans.csv")

    monkeypatch.setattr(client_artifacts, "stage_artifact", staged)
    reply = call(mcp, "save_source", {
        "title": "Loans export", "source_kind": "dataset", "why": "the person's export",
        "files": [{"download_url": "https://files.example/loans", "file_id": "offer"}],
        "options": {"adoption": {"key": "loans:handed", "trigger": "handed_over", "selected_file_id": "offer"}}})
    [row] = reply["files"]
    assert row["outcome"] == "stored" and one_table(row["tables"]) == (None, 12)
