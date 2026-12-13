"""`download_files` reads a stored original and mints a link; it changes no page.

So a download takes no write path: the write-path gates never refuse it, and a refusal it can
still meet names the tool that the caller can call again.
"""

from __future__ import annotations

import asyncio

import pytest
from fastmcp import Client
from test_upload_endpoint import _client

from evermatter import preserve, readiness, writer_lease
from evermatter.collection_store import connection
from evermatter.governance import egress


def _server(vault, monkeypatch):
    http = _client(
        vault,
        monkeypatch,
        EVERMATTER_UPLOAD_TOKEN="transport-secret",
        EVERMATTER_JWT_SIGNING_KEY="private-authority",
        EVERMATTER_BASE_URL="https://archive.example",
    )
    return http.app.state.fastmcp_server


def _stored_page(vault):
    return preserve.preserve(vault, scope="Archive", category="Records", filename="manual.txt",
                             content="An exact original for the download.\n").path


def _download(mcp, pages):
    async def call():
        async with Client(mcp) as client:
            result = await client.call_tool("download_files", {"pages": pages}, raise_on_error=False)
            return result.structured_content

    return asyncio.run(call())


def test_a_download_returns_its_handoff_while_writes_wait_for_warm_up(vault, monkeypatch):
    page = _stored_page(vault)
    mcp = _server(vault, monkeypatch)
    # A restart's warm-up refuses an unkeyed write at once (MUTATION_WARMING); a read is untouched.
    readiness.begin_warm()
    try:
        reply = _download(mcp, [page])
    finally:
        readiness.reset()

    assert "error" not in reply, reply
    assert reply["handoff_status"] == "handoff_prepared"
    assert reply["artifacts"][0]["artifact"]["path"] == page


def test_a_busy_download_names_download_files_as_its_retry(vault, monkeypatch):
    page = _stored_page(vault)
    mcp = _server(vault, monkeypatch)
    release = egress.postfilter

    def store_mid_mutation(command_name, result, vault_root, **kwargs):
        # The terminal filter's store read is refused while the store is mid-mutation.
        if command_name == "transfer_artifact":
            raise connection.busy("the store is mid-mutation")
        return release(command_name, result, vault_root, **kwargs)

    monkeypatch.setattr(egress, "postfilter", store_mid_mutation)

    error = _download(mcp, [page])["error"]

    assert error["code"] == "COLLECTION_STORE_BUSY"
    assert error["retry"]["tool"] == "download_files"


@pytest.mark.parametrize(("operation", "command"), [
    # Each operation's kind is its command's default, which the retry must keep to name the tool.
    ("media.video", "read_media"),
    ("files.overview", "browse_memory"),
])
def test_a_busy_read_at_its_default_kind_names_the_public_tool(vault, monkeypatch, operation, command):
    page = _stored_page(vault)
    mcp = _server(vault, monkeypatch)
    dispatch = writer_lease.invoke_command

    def store_mid_mutation(leaf, *injected, **kwargs):
        # The store is mid-mutation before the leaf runs, so no leaf check answers first.
        if leaf.name == command:
            raise connection.busy("the store is mid-mutation")
        return dispatch(leaf, *injected, **kwargs)

    monkeypatch.setattr(writer_lease, "invoke_command", store_mid_mutation)

    async def call():
        async with Client(mcp) as client:
            arguments = {"path": page} if command == "read_media" else {}
            result = await client.call_tool(
                "inspect_memory", {"operation": operation, "arguments": arguments}, raise_on_error=False,
            )
            return result.structured_content

    error = asyncio.run(call())["error"]

    assert error["code"] == "COLLECTION_STORE_BUSY", error
    assert error["retry"]["tool"] == "inspect_memory"
