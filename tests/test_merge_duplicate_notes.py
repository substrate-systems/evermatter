"""The route that the evermatter-merge skill gives for two notes that say the same works as written."""

from __future__ import annotations

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401

from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import principal
from evermatter.vault_store import projector, read, write

FOLDER = "Knowledge Base/Notes/Insights"
# A second note of one title gets a numbered file. A link by that title opens the first file, so the route keeps the second,
# and the link has to lead on to it.
KEPT, OTHER, LINKING = f"{FOLDER}/Tide table-2.md", f"{FOLDER}/Tide table.md", f"{FOLDER}/Harbour day.md"
KEPT_LINK = f"[[{KEPT.removesuffix('.md')}]]"


def _note(number: int, title: str, body: str, kind: str = "insight", status: str = "active") -> bytes:
    extra = "entity_type: concept\n" if kind == "entity" else ""
    return (
        f"---\ntitle: {title}\ntype: {kind}\n{extra}status: {status}\nexomem_id: 00000000-0000-4000-8000-00000000008{number}\n"
        f"---\n\n# {title}\n\n{body}"
    ).encode()


def _stored(vault, page: str) -> bytes:  # noqa: F811
    with read.snapshot(vault) as view:
        return view.page(page).body


def _served(stored, monkeypatch, folder: str = FOLDER, *kind_and_status: str):  # noqa: F811
    from test_consolidated_tools import _build, _tool

    pages = {
        KEPT.replace(FOLDER, folder): _note(1, "Tide table", "- [rule] Read the table before a trip.\n\n## Relations\n\n- supports [[Harbour day]]\n",
                    *kind_and_status),
        OTHER.replace(FOLDER, folder): _note(2, "Tide table", "- [rule] Read the table before a trip.\n- [rule] Add an hour in winter.\n\n"
                     "## Relations\n\n- supports [[Harbour day]]\n", *kind_and_status),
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

    return call


def test_two_notes_that_say_the_same_become_one_and_come_apart_again(stored, monkeypatch):  # noqa: F811
    """A step of the skill that an agent cannot carry out as it is written, or that leaves the way back unfound."""
    call = _served(stored, monkeypatch)
    pages = (KEPT, OTHER, LINKING)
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


def test_two_notes_that_say_the_same_are_one_superseded_by_the_other_and_both_stay_readable(stored, monkeypatch):  # noqa: F811
    """The tool call for a conclusion that changed: the old note keeps its name and leads on to the newer one."""
    call = _served(stored, monkeypatch)
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        before = {page: call("read_page", {"page": page})["body"] for page in (OTHER, LINKING)}
        call("add_observation", {"note": KEPT, "category": "rule", "text": "Add an hour in winter."})
        call("supersede_note", {"note": OTHER, "by": KEPT, "why": "Says the same as the kept note."})
        kept, other, linking = (call("read_page", {"page": page}) for page in (KEPT, OTHER, LINKING))

    assert "Add an hour in winter." in kept["body"]
    assert (kept["frontmatter"]["status"], other["frontmatter"]["status"]) == ("active", "superseded")
    assert other["frontmatter"]["superseded_by"] == [KEPT_LINK]
    assert (other["body"], linking["body"]) == (before[OTHER], before[LINKING])


ENTITIES = "Knowledge Base/Entities/Concepts"


@pytest.mark.parametrize(("folder", "kind", "status", "refusal", "alone"), [
    (ENTITIES, "entity", "active", "archive the older one", {}),
    # A link to a draft does not count as a link, so the page that has no other one says why.
    (FOLDER, "insight", "draft", "its status is draft", {"unlinked_reason": "The kept note is a draft."}),
])
def test_two_pages_that_the_call_refuses_merge_through_the_archive(
    stored, monkeypatch, folder, kind, status, refusal, alone,  # noqa: F811
):
    call = _served(stored, monkeypatch, folder, kind, status)
    kept_path, other_path, archived = f"{folder}/Tide table-2.md", f"{folder}/Tide table.md", f"{folder}/_archive/Tide table.md"
    kept_link = f"[[{kept_path.removesuffix('.md')}]]"
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        with pytest.raises(AssertionError, match=refusal):
            call("supersede_note", {"note": other_path, "by": kept_path, "why": "Says the same as the kept page."})
        call("add_observation", {"note": kept_path, "category": "rule", "text": "Add an hour in winter."})
        inbound = call("inspect_memory", {"operation": "connections.inbound_links", "arguments": {"target": other_path}})
        assert "Harbour day" in str(inbound)
        call("edit_note", {"action": "replace_text", "note": LINKING, "old_text": "[[Tide table]]",
                           "new_text": kept_link, "why": "Merge.", **alone})
        call("add_observation", {"note": other_path, "category": "fact", "text": f"Merged into {kept_link}."})
        call("manage_memory", {"operation": "files.move", "arguments": {"old_path": other_path, "new_path": archived}})
        call("edit_note", {"action": "set_fields", "note": archived, "fields": {"status": "archived"}, "why": "Merge."})
        kept, other, linking = (call("read_page", {"page": page}) for page in (kept_path, archived, LINKING))

    assert "Add an hour in winter." in kept["body"]
    assert other["frontmatter"]["status"] == "archived"
    assert f"Merged into {kept_link}" in other["body"]
    assert f"Plan it with {kept_link}" in linking["body"]
