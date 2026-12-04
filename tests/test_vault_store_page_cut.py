"""A restricted caller's ranking reads only the pages that its view admits.

OpenSpec join-page-visibility-in-the-store, D8 and D9: a restricted `find` takes its pool and its
ranking statistics from the caller's named pages, and the passage lane's lexical ranking takes its
statistics from the released pages. The restricted answer must be the one that the same caller
gets once the withheld pages are deleted.
"""

# Imported fixtures are requested by each test's arguments.
# ruff: noqa: F811
from __future__ import annotations

from _vault_backend import backend_writer
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_embeddings import catch_up, encoder  # noqa: F401
from test_vault_store_graph_readers import write_pages
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_surface import READ_INVOCATIONS
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_visibility_parity import delete_pages, external_answer

from exomem import commands, embeddings, lexstore, passage_terms, schema
from exomem.collection_store import connection, preview
from exomem.governance.principal import request_scope
from exomem.vault_store import derivation, read, rederive, write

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


def test_a_restricted_passage_ranking_weighs_words_over_the_released_pages_alone(
    stored, encoder, monkeypatch
):
    """With one query word kept, the rarer word alone decides which passages match. Among the
    released Sources "oil" is rarer than "lantern"; the withheld Sources each say "oil", and
    counted over the whole sidecar they made "lantern" the word kept."""
    monkeypatch.setattr(passage_terms, "term_budget", lambda: lexstore.QueryTermBudget(
        max_units=1, max_stems=40, common_fraction=1.0, common_min_pages=100,
    ))
    restrict_external(stored, 'tags: ["secret"]')

    def capture(title, texts, tags=None):
        return commands.op_capture_source(
            stored, schema.load_source_schema(stored), title=title, source_kind="session", tags=tags,
            passages=[{"key": f"{title}-{n}", "text": text} for n, text in enumerate(texts)],
        )["source"]["path"]

    with backend_writer(stored):
        lamp = capture("Lamp log", ["The lantern hangs by the door.", "A lantern lit the stair.", "The lantern swung."])
        fuel = capture("Fuel log", ["Oil for the stove.", "The oil ran low."])
        withheld = [
            capture(f"Cellar log {n}", [f"Oil barrel {n} in the cellar.", f"Oil cask {n}."], tags=["secret"])
            for n in range(6)
        ]
    catch_up(stored)
    index = embeddings.get_embedding_index(stored)

    def lexical_hits(allowed):
        # Outside a write's binding, which would withhold every page from another caller.
        with request_scope(EXTERNAL), read.request_snapshot(stored):
            cut = read.page_cut(stored, "released_pages")
            hits = index.select_passage_terms("lantern oil", 10, allowed_paths=allowed, admitted=cut)
        return [(path, chunk, score) for path, chunk, _ref, score in hits]

    present = lexical_hits({lamp, fuel, *withheld})
    with backend_writer(stored):
        writer = preview.bound_writer(stored)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "delete withheld", deletes=tuple(write.PageDelete(path) for path in withheld),
        ))
        derivation.drain(stored, writer)
    catch_up(stored)
    absent = lexical_hits({lamp, fuel})

    assert {path for path, _chunk, _score in present} == {fuel}
    assert present == absent
