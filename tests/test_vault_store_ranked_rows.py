"""A word search in a store takes its hits' paths from the kept page rows, with the answer of a join with the pages."""

from __future__ import annotations

import itertools
import json
from dataclasses import replace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401

from evermatter import lexstore
from evermatter.vault_store import read, write

KB = "Knowledge Base"
#: Two pages with one text rank equal, so their paths decide; the others differ in length.
TEXTS = {
    f"{KB}/Notes/Insights/Sluice b.md": "sluice gate at the harbour",
    f"{KB}/Notes/Insights/Sluice a.md": "sluice gate at the harbour",
    f"{KB}/Notes/Insights/Sluice long.md": "sluice " + "tide table " * 40 + "harbour",
    f"{KB}/Notes/Insights/Gate.md": "a gate and nothing else",
    f"{KB}/Notes/Insights/index.md": "sluice gate harbour",
    f"{KB}/Sources/Clippings/Sluice source.md": "sluice gate harbour from a clipping",
}
VARIANTS = {
    "plain": {},
    "whole vault": {"scope": "vault"},
    "named paths": {"allowed_paths": set(list(TEXTS)[1:6]) | {f"{KB}/Notes/Insights/Absent.md"}},
    "no navigation": {"exclude_navigation": True},
    "no raw material": {"exclude_raw_material": True},
    "two words": {"min_matched_terms": 2},
    "two words, neither kind": {"min_matched_terms": 2, "exclude_navigation": True, "exclude_raw_material": True},
    "groups": {"corroboration_groups": [["sluic", "gate"], ["tide"]]},
    "groups or two words": {"corroboration_groups": [["tide"]], "min_matched_terms": 2},
    "groups of named paths": {"corroboration_groups": [["gate"]], "allowed_paths": set(list(TEXTS)[:4])},
}


@pytest.fixture
def pages(served, writer):  # noqa: F811
    puts = tuple(write.PagePut(path, f"---\ntype: insight\n---\n# Page\n\n{text}\n".encode()) for path, text in TEXTS.items())
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "seed", puts=puts))
    return served


def ranked(root, k, **options):
    """The answer, and the statements that ranked it."""
    said = []
    real = lexstore.LexicalStore._bm25_query

    def traced(self, conn, *args, **kwargs):
        conn.set_trace_callback(said.append)
        try:
            return real(self, conn, *args, **kwargs)
        finally:
            conn.set_trace_callback(None)

    with pytest.MonkeyPatch.context() as patch, read.request_snapshot(root):
        patch.setattr(lexstore.LexicalStore, "_bm25_query", traced)
        result = lexstore.search_bm25_result(root, "sluice gate harbour", k, **{"scope": "kb", **options})
    assert result.value is not None, result.readiness
    return result.value, [sql for sql in said if "bm25(fts)" in sql]


def test_the_kept_rows_give_the_join_s_answer_without_reading_a_page_row(pages, monkeypatch):
    windows = (1, 2, 50)
    kept = {(name, k): ranked(pages, k, **options) for name, options in VARIANTS.items() for k in windows}
    monkeypatch.setattr(lexstore.LexicalStore, "_stored_catalogue", lambda self, conn: None)
    for (name, k), (answer, statements) in kept.items():
        joined, joined_statements = ranked(pages, k, **VARIANTS[name])
        assert joined, f"{name} matches nothing and proves nothing"
        assert answer == joined, name
        assert statements and not any("pages" in sql for sql in statements), name
        assert any("pages" in sql for sql in joined_statements), name


def counted(root, **options):
    """How many pages hold each word and how many are in scope, with the statements that counted the hits."""
    said = []
    with read.request_snapshot(root), read.snapshot(root) as view:
        conn = view.connection
        conn.set_trace_callback(said.append)
        try:
            found = lexstore.get_store(root)._document_frequency_query(conn, ["sluic", "gate", "tide", "absent"], **options)
        finally:
            conn.set_trace_callback(None)
    return found, [sql for sql in said if "MATCH" in sql]


def test_the_kept_rows_count_a_word_s_pages_as_the_join_does(pages, writer, monkeypatch):  # noqa: F811
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "statuses", puts=tuple(
        write.PagePut(f"{KB}/Notes/Insights/{status}.md", f"---\ntype: insight\nstatus: {status}\n---\n# S\n\nsluice\n".encode())
        for status in ("archived", "active")
    )))
    flags = ("exclude_navigation", "exclude_raw_material")
    variants = [
        {"scope": scope, "exclude_statuses": statuses, **dict(zip(flags, chosen, strict=True))}
        for scope in ("kb", "vault") for statuses in ((), ("archived", "superseded"))
        for chosen in itertools.product((False, True), repeat=2)
    ]
    kept = [counted(pages, **options) for options in variants]
    monkeypatch.setattr(lexstore.LexicalStore, "_stored_catalogue", lambda self, conn: None)
    for options, (found, statements) in zip(variants, kept, strict=True):
        joined, joined_statements = counted(pages, **options)
        assert found == joined, options
        # The kept rows hold no status, so a cut by status counts over the join.
        assert options["exclude_statuses"] or (len(statements) == 1 and "pages" not in statements[0])
        assert any("pages" in sql for sql in joined_statements)
    assert len({str(found) for found, _statements in kept}) > 4, "the exclusions change nothing and prove nothing"


def test_a_ranking_or_a_count_takes_no_python_step_for_a_hit_that_it_leaves_out(pages):
    """Defect: each hit was tested, ranked and counted in Python. Each such step gives up the interpreter lock and
    waits for it again, so searches that ran at once waited for each other."""
    with read.request_snapshot(pages), read.snapshot(pages) as view:
        conn, store = view.connection, lexstore.get_store(pages)
        pool = store._page_pool(conn, store._stored_catalogue(conn), "in_kb", TEXTS)
        store._page_pool(conn, store._stored_catalogue(conn), "in_kb")  # the count's own pool, kept from here on
        taken = []
        conn.row_factory = lambda _cursor, row: taken.append(row) or row
        try:
            best = list(store._ranked_in_pool(conn, '"sluic" OR "gate"', pool, None, 2))
            assert len(best) == 2 < len(pool.paths) and len(taken) <= 2
            taken.clear()
            found, _pages = store._document_frequency_query(conn, ["sluic", "gate"], "kb", pages_in_scope=1)
        finally:
            conn.row_factory = None
    # Beside the counts, the query reads the identity of its snapshot, which is text.
    assert found["sluic"] == 5 and [row for row in taken if isinstance(row[0], int)] == [(found["sluic"],), (found["gate"],)]


def test_a_search_names_the_shorter_list_and_answers_alike_with_either(pages):
    """Defect: a search that lists every page of the vault costs more than its hits do."""
    match = '"sluic" OR "gate"'
    with read.request_snapshot(pages), read.snapshot(pages) as view:
        conn, store = view.connection, lexstore.get_store(pages)
        state = store._stored_catalogue(conn)
        whole = store._page_pool(conn, state, "in_kb")
        assert store._page_pool(conn, state, "in_kb") is whole  # kept for the next search
        assert len(json.loads(whole.named or "[]")) == len(state.pages) - len(whole.paths) < len(whole.paths)
        few = dict(sorted(whole.paths.items())[:3])
        assert json.loads(store._page_pool(conn, state, "in_kb", few.values()).named) == list(few)
        listed = lexstore._PagePool(
            whole.paths, " AND +fts.rowid IN (SELECT value FROM named)", json.dumps(list(whole.paths)))
        for limit in (None, 0, 1, 3, 50):
            assert list(store._ranked_in_pool(conn, match, whole, None, limit)) == list(
                store._ranked_in_pool(conn, match, listed, None, limit)), limit
        # A full-text row that no kept page owns: naming the rows left out would let it in.
        best, rowid, _score = next(store._ranked_in_pool(conn, match, whole, None))
        orphaned = replace(state, pages={path: row for path, row in state.pages.items() if path != best}, pools={})
        pool = store._page_pool(conn, orphaned, "in_kb")
        assert rowid not in {found for _path, found, _score in store._ranked_in_pool(conn, match, pool, None)}


def test_pages_of_equal_rank_order_by_path_across_the_limit(pages, writer):  # noqa: F811
    same = [f"{KB}/Notes/Insights/Twin {letter}.md" for letter in "dbeac"]
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "twins", puts=tuple(
        write.PagePut(path, b"---\ntype: insight\n---\n# Twin\n\nsluice gate harbour\n") for path in same)))
    everything = ranked(pages, 50)[0]
    scores = dict(everything)
    twins = [path for path, _score in everything if path in same]
    assert twins == sorted(same) and len({scores[path] for path in same}) == 1
    for k in range(1, len(everything) + 1):
        assert ranked(pages, k)[0] == everything[:k], k


def test_a_saved_and_a_deleted_page_show_in_the_next_search(pages, writer):  # noqa: F811
    first, gone = f"{KB}/Notes/Insights/Sluice a.md", f"{KB}/Notes/Insights/Sluice b.md"
    assert {first, gone} <= {path for path, _score in ranked(pages, 50)[0]}
    fresh = f"{KB}/Notes/Insights/Fresh.md"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "next", puts=(write.PagePut(fresh, b"---\ntype: insight\n---\n# Fresh\n\nsluice gate\n"),),
        deletes=(write.PageDelete(gone),),
    ))
    found = {path for path, _score in ranked(pages, 50)[0]}
    assert fresh in found and first in found and gone not in found
