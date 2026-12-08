"""A restricted caller's ranking reads only the pages that its view admits.

OpenSpec join-page-visibility-in-the-store, D8 and D9: a restricted `find` takes its pool and its
ranking statistics from the caller's named pages. The restricted answer must be the one that the
same caller gets once the withheld pages are deleted.
"""

# Imported fixtures are requested by each test's arguments.
# ruff: noqa: F811
from __future__ import annotations

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import write_pages
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_surface import READ_INVOCATIONS
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_readers import restrict_external
from test_vault_store_visibility_parity import delete_pages, external_answer

from evermatter.collection_store import connection
from evermatter.vault_store import rederive

FIND = READ_INVOCATIONS["find"]
FIND_ARGUMENTS = {"query": "orchard pruning", "limit": 10, "rerank": False}
SECRET_TAG = "tags: [secret]\n"


def note(title, body, front=""):
    return f"---\ntitle: {title}\ntype: note\n{front}---\n\n{body}\n"


def store_vault(root, released, withheld):
    """The vault in store mode, with `withheld` hidden from the external caller."""
    write_pages(root, {**released, **withheld})
    restrict_external(root, 'tags: ["secret"]')
    build_indexes(root)
    assert migrate_apply(root) == 0


def test_a_restricted_find_answers_as_if_better_ranked_withheld_pages_were_absent(vault):
    """Each withheld page matches the query better than any released page. Admitted after
    ranking, they filled the pool and the reply was empty; admitted before it, the reply holds
    the released pages that a vault without the withheld ones gives, in the same order."""
    released = {
        f"Knowledge Base/Notes/Released/Released {n:03d}.md":
        note(f"Released {n:03d}", f"Orchard note {n} on pruning, quince variety {n}.")
        for n in range(30)
    }
    withheld = {
        f"Knowledge Base/Notes/Withheld/Withheld {n:03d}.md":
        note(f"Withheld {n:03d}", "Orchard orchard orchard pruning orchard.", SECRET_TAG)
        for n in range(60)
    }
    store_vault(vault, released, withheld)

    present = external_answer(FIND, vault, FIND_ARGUMENTS, None)
    delete_pages(vault, withheld)
    absent = external_answer(FIND, vault, FIND_ARGUMENTS, None)

    assert len(present) == 10
    assert {hit["path"] for hit in present} <= released.keys()
    assert present == absent


def test_a_restricted_find_weighs_words_as_if_the_withheld_pages_were_absent(vault):
    """Among the released pages "pruning" is the rarer word, so the page that says it three
    times ranks first. The withheld pages each say "pruning" once: counted in the statistics,
    they made it the common word and put the "orchard" page first."""
    orchard, pruning = "Knowledge Base/Notes/Grove/Grove A.md", "Knowledge Base/Notes/Grove/Grove B.md"
    released = {
        orchard: note("Grove A", "Orchard orchard orchard pruning."),
        pruning: note("Grove B", "Orchard pruning pruning pruning."),
        "Knowledge Base/Notes/Grove/Grove C.md": note("Grove C", "Orchard ladder."),
        **{
            f"Knowledge Base/Notes/Harbour/Tide {n:02d}.md": note(f"Tide {n:02d}", f"Tide table {n} for the harbour.")
            for n in range(40)
        },
    }
    withheld = {
        f"Knowledge Base/Notes/Shed/Shears {n:02d}.md":
        note(f"Shears {n:02d}", f"Pruning shears {n} in the shed.", SECRET_TAG)
        for n in range(40)
    }
    store_vault(vault, released, withheld)

    present = external_answer(FIND, vault, FIND_ARGUMENTS, None)
    delete_pages(vault, withheld)
    absent = external_answer(FIND, vault, FIND_ARGUMENTS, None)

    assert [hit["path"] for hit in present] == [pruning, orchard]
    assert present == absent


def test_a_restricted_find_keeps_its_answer_while_admission_rows_backfill(vault):
    """After an upgrade the owner pass backfills the admission rows that the page cut reads. In
    that window the caller's find takes the route it took before the cut, and finds alike."""
    released = {
        f"Knowledge Base/Notes/Grove/Grove {n}.md": note(f"Grove {n}", f"Orchard note {n} on pruning.")
        for n in range(3)
    }
    withheld = {
        f"Knowledge Base/Notes/Shed/Ledger {n}.md": note(f"Ledger {n}", f"Ledger page {n}.", SECRET_TAG)
        for n in range(5)
    }
    store_vault(vault, released, withheld)
    current = external_answer(FIND, vault, FIND_ARGUMENTS, None)

    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            tx.execute("DROP TABLE page_admission")
            rederive._set(tx, rederive.OWNER_SCHEMA, "1")
    backfilling = external_answer(FIND, vault, FIND_ARGUMENTS, None)

    assert {hit["path"] for hit in current} == released.keys()
    # The window's reply also says that a background pass is checking the stored rows.
    assert backfilling["hits"] == current
