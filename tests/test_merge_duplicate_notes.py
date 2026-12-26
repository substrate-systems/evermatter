"""The route that the evermatter-merge skill gives for two notes that say the same works as written."""

from __future__ import annotations

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401

from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import principal
from evermatter.vault_store import projector, write

FOLDER = "Knowledge Base/Notes/Insights"
# A second note of one title gets a numbered file. A link by that title opens the first file, so the route keeps the second.
KEPT, OTHER, LINKING = f"{FOLDER}/Tide table-2.md", f"{FOLDER}/Tide table.md", f"{FOLDER}/Harbour day.md"
KEPT_LINK = f"[[{KEPT.removesuffix('.md')}]]"


def _note(number: int, title: str, body: str) -> bytes:
    return (
        f"---\ntitle: {title}\ntype: insight\nstatus: active\nexomem_id: 00000000-0000-4000-8000-00000000008{number}\n"
        f"---\n\n# {title}\n\n{body}"
    ).encode()


def test_two_notes_that_say_the_same_merge_into_one_and_the_other_stays_readable(stored, monkeypatch):  # noqa: F811
    """The skill named a step that takes Sources and Evidence only, so an agent could not merge two equal notes."""
    from test_consolidated_tools import _build, _tool

    pages = {
        KEPT: _note(1, "Tide table", "- [rule] Read the table before a trip.\n\n## Relations\n\n- supports [[Harbour day]]\n"),
        OTHER: _note(2, "Tide table", "- [rule] Read the table before a trip.\n- [rule] Add an hour in winter.\n\n"
                     "## Relations\n\n- supports [[Harbour day]]\n"),
        LINKING: _note(3, "Harbour day", "- [rule] Plan it with [[Tide table]].\n"),
    }
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Two equal notes.", puts=tuple(write.PagePut(*page) for page in pages.items()),
        ))
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().projected == 3
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)

    def call(tool: str, arguments: dict) -> dict:
        reply = _tool(mcp, tool, arguments)
        assert "error" not in reply, reply["error"]["message"]
        return reply

    archived = f"{FOLDER}/_archive/Tide table.md"
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        call("add_observation", {"note": KEPT, "category": "rule", "text": "Add an hour in winter."})
        inbound = call("inspect_memory", {"operation": "connections.inbound_links", "arguments": {"target": OTHER}})
        assert "Harbour day" in str(inbound)
        call("edit_note", {"action": "replace_text", "note": LINKING, "old_text": "[[Tide table]]",
                           "new_text": KEPT_LINK, "why": "Merge."})
        call("add_observation", {"note": OTHER, "category": "fact", "text": f"Merged into {KEPT_LINK}."})
        call("manage_memory", {"operation": "files.move", "arguments": {"old_path": OTHER, "new_path": archived}})
        call("edit_note", {"action": "set_fields", "note": archived, "fields": {"status": "archived"}, "why": "Merge."})
        kept, other, linking = (call("read_page", {"page": page}) for page in (KEPT, archived, LINKING))

    assert "Add an hour in winter." in kept["body"]
    assert other["frontmatter"]["status"] == "archived"
    assert f"Merged into {KEPT_LINK}" in other["body"]
    assert f"Plan it with {KEPT_LINK}" in linking["body"]
