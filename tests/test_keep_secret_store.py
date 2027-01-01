"""In a vault that the store holds, a page that keeps a secret on request shows its text in the owner's read alone.

OpenSpec keep-a-typed-secret-on-request. The store derives units, links and passages from a page's bytes, and an embed
takes the text of a unit from there. The sweep of the commands over plain files is in `test_keep_secret_read`.
"""

from __future__ import annotations

import json

import pytest
from test_keep_secret_read import RICH, run, sweep
from test_keep_secret_save import SECRETS, SHORT, shows
from test_managed_collections_migration import coordinator_url as coordinator_url
from test_vault_store_migration import vault as vault
from test_vault_store_read_write import stored as stored
from test_vault_store_read_write import writer as writer
from test_vault_store_write_path import served as served

from evermatter import commands, lexstore, semantic_index
from evermatter.governance import kept_secrets, principal
from evermatter.vault_store import rederive, targets, write

KEPT = "Knowledge Base/Sources/Notes/Harbour locker.md"
NOTE = "Knowledge Base/Notes/Observations/Harbour plan.md"
PLAN = "Knowledge Base/Notes/Observations/Pier.md"
HEAD = (
    "---\ntype: source\nsource_type: note\ntitle: Harbour locker\nexomem_id: 5d1f0c7e-3a5b-4c6d-8e7f-9a0b1c2d3e4f\n"
    "{mark}---\n\n"
)


def store(writer, *, marked: bool) -> None:
    """The kept page, a note that embeds a statement of it, and the page that its text links to."""
    kept = HEAD.format(mark="kept_on_request: true\n" if marked else "") + RICH.replace("[[Harbour plan]]", "[[Pier]]")
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Keep the harbour pages.", puts=(
        write.PagePut(KEPT, kept.encode()),
        write.PagePut(NOTE, f"---\ntype: insight\ntitle: Harbour plan\n---\n\n# Harbour plan\n\n![[{KEPT[:-3]}#^door]]\n".encode()),
        write.PagePut(PLAN, b"---\ntype: insight\ntitle: Pier\n---\n\n# Pier\n\nThe pier stands north.\n"),
    )))


def replies(root) -> dict[str, str]:
    """What a note that embeds a statement of the page, and the links to a page that its text names, show of it."""
    with principal.library_scope():
        embeds = commands.read_memory_stored(root, NOTE, expand_embeds=True)["embeds"]
        linked = targets.inbound_links(root, [PLAN])
    return {"embed": json.dumps(embeds, default=str), "links": repr(linked)}


def test_rows_of_an_older_release_lose_the_text_in_the_first_batch_after_the_upgrade(served, writer, source_schema, monkeypatch):
    # Failure caught: an older release knows no mark, and its rows gave the text to every reader after the upgrade.
    with monkeypatch.context() as older:
        older.setattr(semantic_index, "PARSER_VERSION", semantic_index.PARSER_VERSION - 1)
        older.setattr(kept_secrets, "FIELD", "a_key_of_no_release")
        with writer.handle.transaction() as tx:
            tx.execute("UPDATE store_meta SET value = ? WHERE key = ?",
                       (str(semantic_index.PARSER_VERSION), rederive.PARSER_VERSION))
        store(writer, marked=True)
        assert [name for name, reply in replies(served).items() if not shows(reply)] == []

    monkeypatch.setattr(rederive, "BATCH_PAGES", 1)
    assert rederive.settle(served, writer) == rederive.ADVANCED

    assert not any(shows(reply) for reply in replies(served).values())
    while rederive.settle(served, writer) == rederive.ADVANCED:
        pass
    assert not any(shows(reply) for reply in replies(served).values())
    assert rederive.settle(served, writer) == rederive.IDLE


def test_a_kept_page_without_a_summary_does_not_hold_up_the_pass(served, writer, source_schema):
    # Failure caught: every batch picked the page again, and the walk over the other pages never began.
    store(writer, marked=True)
    with writer.handle.transaction() as tx:
        tx.execute(f"UPDATE {lexstore.lexical_source(tx, 'pages')} SET structure_json = '{{}}' WHERE path = ?", (KEPT,))
        assert rederive._kept_pages_of_an_older_parser(tx, 10) == []


@pytest.mark.parametrize("marked", [True, False])
def test_an_embed_and_a_link_of_a_stored_page_show_no_text(served, writer, source_schema, marked):
    store(writer, marked=marked)

    shown = {name for name, reply in replies(served).items() if shows(reply)}

    # The control is the same page without the mark, which both replies quote.
    assert shown == (set() if marked else {"embed", "links"})


@pytest.mark.parametrize("marked", [True, False])
def test_the_commands_over_a_stored_page_show_no_text(served, writer, source_schema, marked):
    store(writer, marked=marked)

    found = sweep(served, source_schema, KEPT, NOTE)
    shown = set(found)

    # The control is the same page without the mark: the calls that show it then are the calls that the rule stops.
    assert shown == {"read_memory"} if marked else shown >= {"fetch", "get", "graph_context", "read_memory"}, shown
    if marked:
        assert all(json.loads(arguments)["path"] == KEPT for arguments in found["read_memory"]), found


def test_the_owner_reads_a_stored_page_whole(served, writer, source_schema):
    store(writer, marked=True)

    assert shows(run(served, source_schema, "read_memory", {"path": KEPT})) == list(SECRETS)
    for name, arguments in (("fetch", {"id": KEPT}), ("get", {"path": KEPT}), ("find", {"query": "Harbour locker"}),
                            ("find", {"query": SHORT}), ("ask_memory", {"query": "Harbour locker"})):
        assert not shows(run(served, source_schema, name, arguments)), name
