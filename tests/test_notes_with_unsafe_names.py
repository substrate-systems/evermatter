"""A note saved under a name that today's writers refuse is still reached, and one move gives it a safe name.

Before new file names were folded through NFKC, a note titled with a full-width colon (`Plan：notes`)
kept that character in its file name. NFKC turns it into a colon, which no vault name may hold, so every
door refused the note as if it did not exist and a folder listing left it out without saying so. The
end-to-end test drives the real MCP server over a temporary vault holding such a note.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from _public_call import public_call
from fastmcp import Client

from evermatter import call_ledger, commands, page_ids, writer_lease
from evermatter import server as server_module
from evermatter.governance.principal import library_scope

INSIGHTS = "Knowledge Base/Notes/Insights"
OLD_NAME = "Plan：notes.md"
OLD = f"{INSIGHTS}/{OLD_NAME}"
SAFE = f"{INSIGHTS}/Plan notes.md"
IDENTITY = "5f0c2a7e-3b1d-4c8e-9a6f-1d2e3c4b5a69"
LINKING = f"{INSIGHTS}/rollout-review.md"


def _write_old_note(vault: Path) -> bytes:
    """Write the note as a release before the NFKC name rule saved it, with a page that links to it."""
    note = (
        "---\ntype: insight\nstatus: active\ntitle: Plan：notes\n"
        f"evermatter_id: {IDENTITY}\ncreated: 2026-06-14\nupdated: 2026-06-14\ntags: [planning]\n---\n\n"
        "# Plan：notes\n\n## Observations\n\n- [finding] The quokka rollout waits for the second review.\n"
    ).encode()
    (vault / OLD).write_bytes(note)
    (vault / LINKING).write_text(
        "---\ntype: insight\nstatus: active\ncreated: 2026-06-14\nupdated: 2026-06-14\ntags: [planning]\n---\n\n"
        "# Rollout review\n\n## Relations\n\n- supports [[Plan：notes]]\n",
        encoding="utf-8",
    )
    return note


@pytest.fixture
def build(vault: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease"))
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.delenv("EVERMATTER_MCP_TOOL_SHAPE", raising=False)
    call_ledger.reset_chain_cache()
    yield lambda: server_module.build_server(require_auth=False)
    writer_lease.reset_managers_for_tests()


async def _tool(client: Client, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = await client.call_tool(*public_call(name, arguments), raise_on_error=False)
    assert result.structured_content is not None
    return result.structured_content


def test_a_note_named_with_a_fullwidth_colon_is_read_edited_listed_and_moved_to_a_safe_name(build, vault: Path) -> None:
    """Every door refused such a note as missing, so it could not be read, edited, listed or renamed."""
    _write_old_note(vault)
    head = page_ids.id_head(IDENTITY, OLD)

    async def run() -> None:
        async with Client(build()) as client:
            by_path = await _tool(client, "read_page", {"page": OLD})
            assert "quokka rollout" in by_path["body"], by_path
            assert by_path["id"].startswith(f"{head}.")
            by_title = await _tool(client, "read_page", {"page": "Plan：notes"})
            assert by_title["id"] == by_path["id"], by_title
            by_id = await _tool(client, "read_page", {"page": by_path["id"]})
            assert "quokka rollout" in by_id["body"], by_id

            found = await _tool(client, "search_memory", {"query": "quokka rollout"})
            assert [hit["title"] for hit in found["result"]["hits"]] == ["Plan：notes"], found
            listed = await _tool(client, "inspect_memory", {"operation": "files.list", "arguments": {"path": INSIGHTS}})
            assert OLD_NAME in [entry["name"] for entry in listed["entries"]], listed

            edited = await _tool(client, "edit_note", {
                "note": by_path["id"], "action": "replace_text",
                "old_text": "second review", "new_text": "security review", "why": "the review changed",
            })
            assert "error" not in edited, edited
            # The edit lands in the file the note already has: no copy under another name.
            assert "security review" in (vault / OLD).read_text(encoding="utf-8")
            assert not (vault / SAFE).exists()

            # The rescue: moving the note onto its own path gives it the name a new note of its title gets.
            moved = await _tool(client, "manage_memory", {"operation": "files.move", "arguments": {"old_path": OLD, "new_path": OLD}})
            assert moved["user_summary"].startswith(f"Moved {OLD} -> {SAFE} "), moved

            after = await _tool(client, "read_page", {"page": "Plan：notes"})
            assert after["id"].startswith(f"{head}."), after
            assert "security review" in after["body"]

    asyncio.run(run())

    assert not (vault / OLD).exists()
    assert "security review" in (vault / SAFE).read_text(encoding="utf-8")
    assert "title: Plan：notes" in (vault / SAFE).read_text(encoding="utf-8")
    assert "[[Plan notes]]" in (vault / LINKING).read_text(encoding="utf-8")


def test_the_rescue_never_takes_a_name_another_page_holds_and_writers_keep_refusing_the_name(vault: Path) -> None:
    """A rescue that replaced the page already at the safe name, or a writer that made a new full-width colon name."""
    note = _write_old_note(vault)
    taken = (vault / INSIGHTS / "rrf-fusion-beats-score-normalization.md").read_bytes()
    (vault / SAFE).write_bytes(taken)
    other = f"{INSIGHTS}/percentage-based-feature-flag-rollout.md"

    with library_scope():
        with pytest.raises(ValueError, match=r"DEST_EXISTS: destination already exists: Knowledge Base/Notes/Insights/Plan notes\.md"):
            commands.op_move_file(vault, old_path=OLD, new_path=OLD)
        with pytest.raises(ValueError, match=r"INVALID_PATH: Rollout：plan\.md holds a character .* use Rollout plan\.md"):
            commands.op_move_file(vault, old_path=other, new_path=f"{INSIGHTS}/Rollout：plan.md")
        with pytest.raises(ValueError, match=r"UNSAFE_PATH"):
            commands.op_create_file(vault, path=f"{INSIGHTS}/Launch：notes.md", content="# Launch\n\nBody.\n")

    assert (vault / OLD).read_bytes() == note
    assert (vault / SAFE).read_bytes() == taken
    assert (vault / other).is_file() and not (vault / INSIGHTS / "Rollout：plan.md").exists()
    assert sorted(path.name for path in (vault / INSIGHTS).glob("Launch*")) == []
