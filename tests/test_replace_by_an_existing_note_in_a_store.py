"""`supersede_note` with `by` in a vault whose pages live in the store: both notes change in one commit."""

from __future__ import annotations

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401

from evermatter import write_intake
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import principal
from evermatter.vault_store import projector, write

FOLDER = "Knowledge Base/Notes/Insights"
OLD, NEW = f"{FOLDER}/Tide rule.md", f"{FOLDER}/Harbour rule.md"
WHY = "The harbour rule covers the tides too."


def _note(number: int, title: str, other: str) -> bytes:
    return (
        f"---\ntitle: {title}\ntype: insight\nstatus: active\nexomem_id: 00000000-0000-4000-8000-00000000009{number}\n"
        f"---\n\n# {title}\n\n- [rule] {title}: read the table before a trip.\n\n## Relations\n\n- supports [[{other}]]\n"
    ).encode()


def test_an_existing_note_takes_the_place_of_an_older_one_in_a_store_vault(stored, monkeypatch):  # noqa: F811
    from test_consolidated_tools import _build, _tool

    pages = {OLD: _note(1, "Tide rule", "Harbour rule"), NEW: _note(2, "Harbour rule", "Tide rule")}
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Two rules.", puts=tuple(write.PagePut(*page) for page in pages.items()),
        ))
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().projected == 2
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    mcp = _build(monkeypatch)

    def call(tool: str, arguments: dict) -> dict:
        reply = _tool(mcp, tool, arguments)
        assert "error" not in reply, reply["error"]["message"]
        return reply

    with principal.request_scope(principal.owner_principal(surface="mcp")):
        before = {page: call("read_page", {"page": page}) for page in (OLD, NEW)}
        request = {"note": "Tide rule", "by": "Harbour rule", "why": WHY}
        # The title look-up trails the store after a save of another note; the call still finds the note on arrival.
        call("create_note", {
            "title": "Ferry times", "type": "insight", "unlinked_reason": "No other note is about ferries.",
            "content": "# Ferry times\n\n## Observations\n\n- [finding] The ferry leaves at nine.\n",
        })
        admission, carried = write_intake.admission, []
        monkeypatch.setattr(write_intake, "admission", lambda command, injected, arguments: (
            carried.append(arguments.get("by")) or admission(command, injected, arguments)))
        call("supersede_note", {**request, "preview": True})
        assert call("read_page", {"page": OLD})["frontmatter"]["status"] == "active"
        call("supersede_note", request)
        call("supersede_note", request)
        assert [value for value in carried if value] == ["evermatter://memory/00000000-0000-4000-8000-000000000092"] * 3
        older, newer = (call("read_page", {"page": page}) for page in (OLD, NEW))
        [timeline] = call("inspect_memory", {"operation": "review.evolution", "arguments": {"path": OLD}})["timelines"]
        history = call("read_page", {"page": NEW, "part": "history"})["history"]

    assert older["frontmatter"]["status"] == "superseded"
    assert older["frontmatter"]["superseded_by"] == [f"[[{NEW.removesuffix('.md')}]]"]
    assert newer["frontmatter"]["status"] == "active"
    assert newer["frontmatter"]["supersedes"] == f"[[{OLD.removesuffix('.md')}]]"
    assert (older["body"], newer["body"]) == (before[OLD]["body"], before[NEW]["body"])
    assert [version["path"] for version in timeline["versions"]] == [OLD, NEW]
    assert WHY in timeline["versions"][0]["transition"]["reason"]
    assert [(entry["op"], WHY in entry["summary"]) for entry in history] == [("replace", True)]
