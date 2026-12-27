"""No count of statements and no list of categories tells of a folder that `_access.yaml` closes.

A store's rows are older than the closing until the background pass reaches their pages, so the pass is
held here. The caller is the owner, for whom no release bound applies.
"""

from __future__ import annotations

import json

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_served import call, commit, store_thread

from evermatter import semantic_language_registry
from evermatter.collection_store import connection
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import rederive, write
from evermatter.vocabulary import registry, usage

SECRET = "tidemarkword"
SHUT = "Knowledge Base/Notes/Shut/harbour.md"
OPEN = "Knowledge Base/Notes/lantern.md"
FACTS = {"query": "", "categories": ["tidefact"], "limit": 1}


def page(title: str, number: int, updated: str, *lines: str) -> bytes:
    return (
        f"---\ntitle: {title}\ntype: insight\nstatus: active\nupdated: {updated}\n"
        f"exomem_id: 6f1f3a52-3c55-4d0b-9a53-00000000000{number}\n---\n# {title}\n\n" + "\n".join(lines) + "\n"
    ).encode()


@pytest.mark.timeout(300)
def test_category_counts_leave_out_a_folder_from_the_first_request_after_its_closing(stored, monkeypatch):  # noqa: F811
    def ask(**arguments):
        return call(stored, "ask_memory", result_level="unit", **arguments)

    def told():
        return {
            "list": json.dumps(ask(query="", list_categories=True)),
            "near": json.dumps(ask(query="", categories=["tidemarkwork"])),
            "paged": ask(**FACTS)["total"],
            "widened": ask(**FACTS, widen_categories=True)["total"],
        }

    rules = stored / "Knowledge Base/_access.yaml"
    before = rules.read_bytes() if rules.exists() else b"readonly: []\n"
    with store_thread(stored):
        commit(stored, puts=(
            write.PagePut(SHUT, page(
                "Harbour", 1, "2020-01-01", *(f"- [{SECRET}] Tide words {n}. ^s{n}" for n in range(4)),
                *(f"- [tidefact] Lamp words {n}. ^f{n}" for n in range(12)),
            )),
            write.PagePut(OPEN, page(
                "Lantern", 2, "2026-01-01", "- [tidefact] Lantern words. ^l1", "- [tidefact] Pier words. ^l2",
            )),
        ))
        opened = told()
        assert SECRET in opened["list"] and SECRET in opened["near"]
        assert "tidefact (14)" in opened["list"]
        assert (opened["paged"], opened["widened"]) == (14, 14)

        monkeypatch.setattr(rederive, "settle", lambda *_a, **_k: rederive.WAITING)
        rules.write_text("excluded:\n  - Notes/Shut\n", encoding="utf-8")

        closed = told()
        assert SECRET not in closed["list"] and SECRET not in closed["near"]
        assert "tidefact (2)" in closed["list"]
        assert (closed["paged"], closed["widened"]) == (2, 2)

        rules.write_bytes(before)
        assert told()["list"] == opened["list"], "a kept answer follows the rules back too"


@pytest.mark.timeout(300)
def test_a_kept_category_list_ends_with_the_closing_that_moves_no_store_revision(stored, writer):  # noqa: F811
    def revision():
        with connection.open_reader(connection.store_path(stored), governed=False) as reader:
            return reader.execute("SELECT revision FROM store_mode").fetchone()[0]

    def in_use():
        with request_scope(owner_principal(surface="mcp")):
            found = usage.categories_in_use(stored, snapshot)
        assert found.available, found
        return dict(found.counts)

    write.commit(writer, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "Two pages.", puts=(
        write.PagePut(SHUT, page("Harbour", 1, "2020-01-01", f"- [{SECRET}] Tide words. ^s1")),
        write.PagePut(OPEN, page("Lantern", 2, "2026-01-01", "- [tidefact] Lantern words. ^l1")),
    )))
    snapshot = registry.load(semantic_language_registry.CATEGORY_SPEC, stored)
    opened, at = in_use(), revision()
    assert opened[SECRET] == 1

    (stored / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Notes/Shut\n", encoding="utf-8")

    closed = in_use()
    assert revision() == at
    assert SECRET not in closed and closed["tidefact"] == 1
