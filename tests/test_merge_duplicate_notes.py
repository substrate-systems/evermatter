"""The route that the evermatter-merge skill gives for two notes that say the same works as written."""

from __future__ import annotations

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401

from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import principal
from evermatter.vault_store import projector, read, write

FOLDER = "Knowledge Base/Notes/Insights"
# A second note of one title gets a numbered file. A link by that title opens the first file, so the route keeps the second.
KEPT, OTHER, LINKING = f"{FOLDER}/Tide table-2.md", f"{FOLDER}/Tide table.md", f"{FOLDER}/Harbour day.md"


def _note(number: int, title: str, body: str) -> bytes:
    return (
        f"---\ntitle: {title}\ntype: insight\nstatus: active\nexomem_id: 00000000-0000-4000-8000-00000000008{number}\n"
        f"---\n\n# {title}\n\n{body}"
    ).encode()


def _stored(vault, page: str) -> bytes:  # noqa: F811
    with read.snapshot(vault) as view:
        return view.page(page).body


def test_two_notes_that_say_the_same_become_one_and_come_apart_again(stored, monkeypatch):  # noqa: F811
    """A step of the skill that an agent cannot carry out as it is written, or that leaves the way back unfound."""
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
    before = {page: _stored(stored, page) for page in pages}
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        joined = call("manage_memory", {
            "operation": "files.move", "arguments": {"old_path": OTHER, "new_path": archived, "merged_into": KEPT},
        })
        by_name, by_path, other = (call("read_page", {"page": page}) for page in ("Tide table", OTHER, archived))

        assert joined["user_summary"].startswith("\u201cTide table\u201d is now part of \u201cTide table\u201d. Nothing was deleted")
        assert {by_name["path"], by_path["path"]} == {KEPT}
        assert other["frontmatter"]["status"] == "archived" and "Add an hour in winter." in other["body"]
        assert _stored(stored, LINKING) == before[LINKING]

        # The way back starts from the old name alone, as a later session does it.
        entry = by_name["frontmatter"]["merged_from"][-1]
        call("manage_memory", {"operation": "files.move", "arguments": {"old_path": entry["archived"], "new_path": entry["path"]}})

    assert {page: _stored(stored, page) for page in pages} == before
