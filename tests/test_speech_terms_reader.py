"""A recording's transcript reaches its reader with the vault's speech terms beside it, and no other result does.

The speech engine never receives the terms. A page read or a search that returns transcript text carries them, so
the agent reading a misheard name can resolve it to the listed term. The tests drive the real MCP server over a
temporary vault, so the field must also survive the release filters and the public tool shaping.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from _public_call import public_call
from _speech_terms import save_terms
from fastmcp import Client

from evermatter import (
    call_ledger,
    speech_terms,
    writer_lease,
)
from evermatter import server as server_module
from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope
from evermatter.vocabulary import registry

RECORDING = "Knowledge Base/Evidence/Test/calls/supplier-call.m4a"
PICTURE = "Knowledge Base/Evidence/Test/labels/crate-label.png"
NOTE = "Knowledge Base/Notes/Insights/autovacuum-thresholds-prevent-table-bloat.md"
# The engine heard the listed term "Quellbrook" as "Kwellbrook".
TRANSCRIPT = "[0:05] the Kwellbrook delivery moves to Thursday\n[0:40] Zarnowick Halvery confirms the crates"


def _write_media(vault: Path, rel: str, media_type: str, extracted_by: str, text: str) -> None:
    original = vault / rel
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(b"\x00media")
    (vault / f"{rel}.md").write_text(
        f"---\ntype: source\nsource_type: other\ncaptured: 2026-07-02\nmedia_type: {media_type}\n"
        f"evidence_file: {rel}\nextracted_by: {extracted_by}\ntags: [evidence]\n---\n\n"
        f"# Evidence: {Path(rel).name}\n\n## Extracted text\n\n{text}\n",
        encoding="utf-8",
    )


@pytest.fixture
def server(vault: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease"))
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.delenv("EVERMATTER_MCP_TOOL_SHAPE", raising=False)
    call_ledger.reset_chain_cache()
    _write_media(vault, RECORDING, "audio", "faster-whisper:large-v3+timed", TRANSCRIPT)
    # A picture's extracted text is no transcript, so its read carries no terms.
    _write_media(vault, PICTURE, "image", "tesseract", "Crate 14 for the Thursday delivery")
    yield lambda: server_module.build_server(require_auth=False)
    writer_lease.reset_managers_for_tests()


async def _tool(client: Client, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = await client.call_tool(*public_call(name, arguments), raise_on_error=False)
    assert result.structured_content is not None
    return result.structured_content


def _replies(build) -> dict[str, dict[str, Any]]:
    """A read and a search of the recording, a read of a picture, and a read and a search of a note."""

    async def run() -> dict[str, dict[str, Any]]:
        async with Client(build()) as client:
            return {
                "recording read": await _tool(client, "read_page", {"page": f"{RECORDING}.md"}),
                "recording found": (await _tool(client, "search_memory", {"query": "Kwellbrook delivery", "mode": "keyword"}))["result"],
                "picture read": await _tool(client, "read_page", {"page": f"{PICTURE}.md"}),
                "note read": await _tool(client, "read_page", {"page": NOTE}),
                "note found": (await _tool(client, "search_memory", {"query": "autovacuum thresholds", "mode": "keyword"}))["result"],
            }

    return asyncio.run(run())


def test_the_terms_ride_beside_a_transcript_and_nowhere_else(server, vault: Path) -> None:
    """Catches terms that never reach the reader of a misheard name, and terms that leak onto every other result."""
    save_terms(vault, ["Quellbrook", "Zarnowick Halvery"])

    replies = _replies(server)

    assert "Kwellbrook" in replies["recording read"]["body"]
    assert any(hit.get("media_type") == "audio" for hit in replies["recording found"]["hits"]), replies["recording found"]
    for reply in ("recording read", "recording found"):
        field = replies[reply][speech_terms.FIELD]
        assert field["terms"] == ["Quellbrook", "Zarnowick Halvery"] and "left_out" not in field, reply
        assert field["label"] == speech_terms.LABEL
    assert replies["note found"]["hits"], replies["note found"]
    assert "Crate 14" in replies["picture read"]["body"]
    for reply in ("picture read", "note read", "note found"):
        assert speech_terms.FIELD not in replies[reply], reply


def test_a_vault_without_terms_adds_no_field(server) -> None:
    """Catches an empty field on every transcript, which tells the reader nothing and costs it on each read."""
    replies = _replies(server)

    assert "Kwellbrook" in replies["recording read"]["body"]
    assert all(speech_terms.FIELD not in reply for reply in replies.values()), replies


BROKEN_OVERLAYS = [
    # A hand edit that leaves a flow mapping open.
    pytest.param("schema_version: 1\nentries:\n  term-00: {label: Quellbrook\n", id="malformed YAML"),
    # One label spans two lines, which the registry refuses, beside a valid term.
    pytest.param(
        'schema_version: 1\nentries:\n  term-00: {label: "Quell\\nbrook"}\n  term-01: {label: Zarnowick Halvery}\n',
        id="an entry that fails validation",
    ),
    pytest.param(
        "schema_version: 1\nentries: {}\n# " + "x" * registry.MAX_OVERLAY_BYTES + "\n", id="an overlay too large to read"
    ),
]


@pytest.mark.parametrize("overlay", BROKEN_OVERLAYS)
def test_a_broken_overlay_reads_unchecked_and_never_as_no_terms(server, vault: Path, overlay: str) -> None:
    """Catches a broken overlay read as the shipped pack's empty list, which tells the reader the vault lists no terms."""
    path = speech_terms.registry_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(overlay, encoding="utf-8")
    registry.invalidate(vault)

    replies = _replies(server)

    for reply in ("recording read", "recording found"):
        field = replies[reply][speech_terms.FIELD]
        assert field["unchecked"] is True and "terms" not in field, (reply, field)
        # The label names the call that shows why, as the public tools spell it: no public tool is `schema_memory`.
        assert "schema.inspect" in field["label"] and "schema_memory" not in field["label"], field
    for reply in ("picture read", "note read", "note found"):
        assert speech_terms.FIELD not in replies[reply], reply


def test_every_reply_with_a_recordings_words_holds_a_transcript(vault: Path) -> None:
    """Catches a kind of reply that shows words of a transcript and is not known as one, and one without any words."""
    save_terms(vault, ["Quellbrook"])
    talk, picture = {"media_type": "audio"}, {"media_type": "image"}
    shown = [
        {"hits": [picture, {**talk, "excerpt": "the Kwellbrook delivery"}]},
        {"frontmatter": talk, "body": "[0:05] the Kwellbrook delivery", "window": {"offset": 0}},
        {"spoken": [{"timestamp_sec": 5.0, "text": "the Kwellbrook delivery"}]},
    ]
    silent = [
        {"hits": [talk, {**picture, "excerpt": "Crate 14"}]}, {"frontmatter": talk, "body": "Not read yet."},
        {"frontmatter": picture, "body": "## Extracted text\n\nCrate 14\n"},
        {"spoken": [{"timestamp_sec": 5.0, "read_with": "read_page(...)"}]}, {},
    ]
    with library_scope():
        assert [speech_terms.beside(vault, reply)[speech_terms.FIELD]["terms"] for reply in shown] == [["Quellbrook"]] * 3
        assert [speech_terms.beside(vault, reply) for reply in silent] == [{}] * len(silent)


def test_a_long_list_ends_at_a_whole_term_and_a_guest_gets_none(vault: Path) -> None:
    """Catches a term cut in half or a list that crowds out the transcript, and the vault's list shown to a guest."""
    listed = [f"Quellbrook Halvery {n:03d}".ljust(50, "x") for n in range(speech_terms.MAX_CHARS // 50 + 2)]
    save_terms(vault, listed)

    with library_scope():
        field = speech_terms.reader_field(vault)
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp", resolved=True)):
        guest = speech_terms.reader_field(vault)

    assert field is not None and field["terms"] == listed[: speech_terms.MAX_CHARS // 50]
    assert field["left_out"] == len(listed) - len(field["terms"])
    assert guest is None
