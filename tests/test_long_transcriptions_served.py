"""A long transcription on the way that an app takes: an MCP client, HTTP, the tool surface, the save.

The tests beside this one call the command itself. The tool surface checked each argument before the command ran and kept
the former limit of 100,000 characters, so an app was refused although those tests passed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest
from _connection_origin import broker_server
from duplicate_fixtures import index
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from mcp.shared.exceptions import MCPError
from test_agent_upload_handoff import (  # noqa: F401 - upload_env is a fixture
    _mcp_client,
    _post,
    _prepare,
    _reply,
    upload_env,
)
from test_long_transcriptions import (  # noqa: F401 - _small_pages is an autouse fixture
    FORMER_LIMIT,
    _assert_found,
    _assert_whole,
    _small_pages,
    _spoken,
)

from evermatter import client_artifacts, commands, request_size, server_runtime
from evermatter.public_surface import public_surface

LIMIT = client_artifacts.MAX_TRANSCRIPTION_CHARS
SAVES = {
    "save_source": {"title": "A long talk", "source_kind": "session"},
    "save_evidence": {"scope": "Orchard", "category": "Talks"},
}
both_saves = pytest.mark.parametrize("tool", sorted(SAVES))


def _arguments(tool: str, handle: dict, text: str) -> dict:
    return {**SAVES[tool], "files": [handle], "detail": "full",
            "options": {"transcriptions": [{"file_id": handle["file_id"], "text": text}]}}


@pytest.fixture
def address(upload_env, monkeypatch, tmp_path) -> Iterator[str]:  # noqa: F811
    """The real server with its HTTP layers on a local port; its caller is the fixture's synthetic login."""
    monkeypatch.setattr(server_runtime.LocalRuntimeActivation, "start", lambda _self: None)
    for off in ("MEDIA_EXTRACTION", "CLIP", "WARMUP"):
        monkeypatch.setenv(f"EVERMATTER_DISABLE_{off}", "1")
    served = _mcp_client(upload_env, monkeypatch, tmp_path).transport.server
    with broker_server(served.http_app()) as port:
        yield f"http://127.0.0.1:{port}/mcp"


def _held(env, tool: str, data: bytes) -> dict:
    lane = tool.removeprefix("save_")
    uploaded = _post(env, _prepare(env, data, lane=lane), data, filename="talk.mp3", lane=lane)
    assert uploaded.status_code == 201, uploaded.text
    return uploaded.json()["file"]


def _call(address: str, tool: str, arguments: dict) -> dict:
    async def run() -> dict:
        async with Client(StreamableHttpTransport(address)) as client:
            return await _reply(client, tool, arguments)

    return asyncio.run(run())


@both_saves
@pytest.mark.parametrize("length", [FORMER_LIMIT + 1, LIMIT, LIMIT + 1])
def test_the_tool_surface_states_no_limit_of_its_own(tool: str, length: int) -> None:
    """One place refuses a text that is too long, and it names the way on; the surface's own check could only say a type."""
    call = _arguments(tool, {"file_id": "talk", "download_url": "https://files.example.test/talk"}, "x" * length)

    _command, leaf = public_surface().resolve(
        tool, call, commands.PRODUCT_COMMANDS, strict=True, passthrough=frozenset())

    assert [len(item["text"]) for item in leaf["transcriptions"]] == [length]


@both_saves
def test_an_app_saves_a_long_transcription_whole_and_finds_its_last_line(tool: str, upload_env, address) -> None:  # noqa: F811
    vault, text = upload_env[0], _spoken()
    index(vault)

    reply = _call(address, tool, _arguments(tool, _held(upload_env, tool, b"synthetic recording"), text))

    assert len(text) > FORMER_LIMIT and not reply["is_error"] and "files" in reply, reply["text"][:600]
    [row] = reply["files"]
    assert row["transcription"]["state"] == "recorded", row
    page = vault / (row.get("page") or row["transcription"]["page"])
    _assert_whole(vault, page, text)
    _assert_found(vault, page)


@both_saves
def test_an_app_reads_the_figure_and_the_way_on_for_a_runaway_transcription(tool: str, upload_env, address) -> None:  # noqa: F811
    """The refused call takes nothing with it: the same file is then saved without the text, as the refusal says."""
    handle = _held(upload_env, tool, b"synthetic recording")

    refused = _call(address, tool, _arguments(tool, handle, "x" * (LIMIT + 1)))

    said = str(refused["error"])
    assert f"{LIMIT + 1:,}" in said and f"at most {LIMIT:,}" in said, said
    assert "save the text as a file of its own" in said, said
    saved = _call(address, tool, {**SAVES[tool], "files": [handle], "detail": "full"})
    assert saved["files"][0]["outcome"] == "stored", saved


def test_a_call_over_the_size_of_one_request_says_that_nothing_ran_and_the_way_on(upload_env, address) -> None:  # noqa: F811
    """Two million characters of three bytes each pass the limit in characters and not the limit of one request."""
    handle = _held(upload_env, "save_evidence", b"synthetic recording")
    text = "\u6797\u6a94\u5712" * (LIMIT // 3)
    assert len(text) <= LIMIT and len(text.encode()) > request_size.MAX_REQUEST_BYTES

    with pytest.raises(MCPError) as refused:
        _call(address, "save_evidence", _arguments("save_evidence", handle, text))

    said = refused.value.error.message
    assert said == request_size.REFUSAL
    assert said.startswith("Nothing ran and nothing was saved") and "upload_files" in said and "4 MiB" in said
    assert _call(address, "save_evidence", {**SAVES["save_evidence"], "files": [handle]})["is_error"] is False
