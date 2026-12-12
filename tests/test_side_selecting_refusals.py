"""Wrong-side maintenance refusals name the argument that selects the side."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastmcp import Client

from evermatter import server as server_module
from evermatter import serving_vault, writer_lease


@pytest.fixture
def server(vault, monkeypatch, tmp_path):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease"))
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    yield server_module.build_server(require_auth=False)
    writer_lease.reset_managers_for_tests()


def _call(server, tool: str, operation: str, arguments: dict) -> dict:
    async def run() -> dict:
        async with Client(server) as client:
            result = await client.call_tool(
                tool,
                {"operation": operation, "arguments": arguments},
                raise_on_error=False,
            )
            return result.structured_content or json.loads(result.content[0].text)

    return asyncio.run(run())


def test_a_write_sent_to_the_read_tool_names_the_preview_argument(server) -> None:
    result = _call(server, "inspect_memory", "maintenance.reconcile", {})

    assert result["error"]["message"] == (
        "maintenance.reconcile without dry_run=true is a write operation: "
        "send it to manage_memory, or set dry_run=true here instead. Nothing was saved. "
        + serving_vault.FAILED_WRITE_RULE
    )


def test_a_preview_sent_to_the_write_tool_names_the_commit_argument(server) -> None:
    result = _call(server, "manage_memory", "maintenance.reconcile", {"dry_run": True})

    assert result["error"]["message"] == (
        "maintenance.reconcile with dry_run=true is a read operation: "
        "send it to inspect_memory, or leave out dry_run here instead. Nothing was read or changed."
    )


def test_a_kind_the_tool_does_not_serve_keeps_the_wrong_door_refusal(server) -> None:
    result = _call(server, "manage_memory", "maintenance.job", {})

    assert result["error"]["message"] == (
        "maintenance.job is an operation of inspect_memory. Nothing was saved. " + serving_vault.FAILED_WRITE_RULE
    )
