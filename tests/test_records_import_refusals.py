"""A refusal of a records call names the tool that the client in hand can call (start-records-from-saved-files).

The call goes through an MCP tool, as an agent's client sends it.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from evermatter import server as server_module
from evermatter.governance.principal import local_owner_principal, request_scope


@pytest.fixture
def mcp(vault, monkeypatch):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
    return server_module.build_server(require_auth=False)


def test_a_read_sent_to_the_write_tool_names_the_read_tool_the_client_has(mcp):
    """Defect: the refusal named `read_records`, which this client does not list, so the agent guessed."""
    listed = {tool.name for tool in asyncio.run(mcp.list_tools())}
    with request_scope(local_owner_principal(surface="mcp")):
        result = asyncio.run(mcp.call_tool("manage_memory", {"operation": "records.import", "arguments": {
            "collection": "00000000-0000-4000-8000-000000000000",
            "import_request": {"mode": "status", "continuation": "import-job:" + "0" * 32}}}, run_middleware=True))
    message = (result.structured_content or json.loads(result.content[0].text))["error"]["message"]
    named = message.split("send it to ")[1].split(".")[0].split(" ")[0].rstrip(",")
    assert named in listed, message


def test_an_import_in_a_vault_without_a_collection_store_does_not_send_the_agent_to_a_second_refusal(mcp):
    """Defect: the refusal said to create the collection and preview the file into it, and in a vault without a
    collection store that preview is refused as well."""
    with request_scope(local_owner_principal(surface="mcp")):
        result = asyncio.run(mcp.call_tool("inspect_memory", {"operation": "records.import", "arguments": {
            "import_request": {"mode": "preview", "source_ref": "Knowledge Base/Evidence/club/loans.csv"}}},
            run_middleware=True))
    error = (result.structured_content or json.loads(result.content[0].text))["error"]
    assert error["code"] == "IMPORT_UNAVAILABLE"
    assert "create the collection" not in error["message"] and "with or without a collection" in error["message"]
