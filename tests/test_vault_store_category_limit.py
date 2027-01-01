"""A store derived under the earlier category limit derives again only its pages with a longer list.

OpenSpec change `raise-the-category-limit`, tasks 2.1 to 2.3. The vault is the migration suite's
generated vault in store mode, with the store's writer bound as the store thread holds it. A store
"derived under 8" is built here as an older build left it: its pages are committed while the limit
is 8, and its `store_meta` holds no category-limit key. "Starting this build" is the limit going
back to 32 with the same store. The limit batches run one per call, as the store thread's tick runs
them, through the real derivation.
"""

from __future__ import annotations

import json
from contextlib import closing

import pytest
import test_vault_store_embeddings as store_vectors
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_sensitivity_lineage import HEALTH
from test_vault_store_migration import ALPHA, BETA, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import restrict_external

from evermatter import find, lexstore, semantic_index, semantic_units
from evermatter.collection_store import connection
from evermatter.vault_store import derive, mode, rederive, write

NOTES = "Knowledge Base/Notes"
LONG_COMPACT = f"{NOTES}/Long compact.md"
LONG_RICH = f"{NOTES}/Long rich.md"
SHORT = f"{NOTES}/Short list.md"
#: A hand-written file outside the managed root: the store does not own it, but derives it.
OUTSIDE = "Outside.md"
NINE = [f"c{index}" for index in range(1, 10)]


def page(title: str, body: str) -> bytes:
    return f"---\ntitle: {title}\ntype: note\n---\n# {title}\n\n{body}".encode()


HAND_WRITTEN = {
    LONG_COMPACT: page("Long compact", f"- [{', '.join(NINE)}] The harbour gate stays shut at night\n"),
    LONG_RICH: page("Long rich", f"## Decision\n- category: {', '.join(NINE)}\n\nShip the harbour lamp.\n"),
    SHORT: page("Short list", "- [c1, c2, c3] The tide table hangs by the door\n"),
}


def rows(root, sql, *arguments):
    """The store's tables read whole: an unguarded reader, which the store guard would deny these tables."""
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return reader.execute(sql, arguments).fetchall()


def meta(root, key):
    found = rows(root, "SELECT value FROM store_meta WHERE key = ?", key)
    return found[0][0] if found else None


def unit_categories(root, rel):
    """Each unit of the page with its categories in order, as the derived rows hold them."""
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        units = reader.execute(
            f"SELECT unit_ref, category_key FROM {lexstore.lexical_source(reader, 'semantic_units')} "
            "WHERE parent_path = ? ORDER BY unit_ref", (rel,),
        ).fetchall()
        return sorted(
            [primary, *(key for (key,) in reader.execute(
                f"SELECT category_key FROM {lexstore.lexical_source(reader, lexstore.UNIT_CATEGORIES)} "
                "WHERE parent_path = ? AND occurrence_key = ? ORDER BY position", (rel, ref),
            ))]
            for ref, primary in units
        )


def generations(root):
    """Every page's generation and every unit row's, by path: the limit must move none of them."""
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        pages = reader.execute(
            f"SELECT path, json_extract(structure_json, '$.parent_generation') "
            f"FROM {lexstore.lexical_source(reader, 'pages')} ORDER BY path"
        ).fetchall()
        units = reader.execute(
            f"SELECT DISTINCT parent_path, parent_generation FROM {lexstore.lexical_source(reader, 'semantic_units')} "
            "ORDER BY 1, 2"
        ).fetchall()
    return pages, units


def unit_rows(root, rel):
    """The page's unit rows whole, to show that a page the batches do not derive keeps every row."""
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return reader.execute(
            f"SELECT * FROM {lexstore.lexical_source(reader, 'semantic_units')} WHERE parent_path = ? "
            "ORDER BY unit_ref", (rel,),
        ).fetchall()


def domain_paths(root):
    """Every path that a pass walks, in its order: the stored pages and the files the store does not own."""
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return [path for (path,) in reader.execute(f"{rederive.page_domain(reader)} ORDER BY path")]


def derive_under_8(root, bound, monkeypatch, *, then=None):
    """Leave the store as an older build did: the hand-written pages derived under 8 and no limit key.

    ``then`` runs while the limit is still 8, as the older build's other work did.
    """
    with monkeypatch.context() as earlier:
        earlier.setattr(semantic_units, "MAX_CATEGORIES", 8)
        write.commit(bound, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "Hand-written pages.", puts=tuple(
            write.PagePut(rel, body) for rel, body in HAND_WRITTEN.items()
        )))
        with bound.handle.transaction() as tx:
            tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.CATEGORY_LIMIT,))
        if then is not None:
            then()
    find.clear_cache()
    return root


@pytest.fixture
def derived_under_8(stored, writer, monkeypatch):  # noqa: F811
    return derive_under_8(stored, writer, monkeypatch)


@pytest.fixture
def derivations(monkeypatch):
    """Each page that a derivation of stored pages derives again, in order."""
    derived: list[str] = []
    original = derive.rederive_pages

    def recording(tx, root, rels, **keywords):
        derived.extend(rels)
        return original(tx, root, rels, **keywords)

    monkeypatch.setattr(derive, "rederive_pages", recording)
    return derived


def settle_to_the_end(root, bound, limit=200):
    outcomes = []
    for _ in range(limit):
        outcomes.append(rederive.settle(root, bound))
        if outcomes[-1] in (rederive.DONE, rederive.IDLE):
            return outcomes
    raise AssertionError(f"the job did not finish in {limit} batches: {outcomes}")


def test_a_store_derived_under_8_derives_exactly_its_pages_with_a_longer_list(
    derived_under_8, writer, derivations,  # noqa: F811
):
    root = derived_under_8
    assert unit_categories(root, LONG_COMPACT) == [], "under 8 the long compact line is plain Markdown"
    assert unit_categories(root, LONG_RICH) == [["decision"]], "under 8 the rich block keeps its title category"
    short_rows = unit_rows(root, SHORT)
    before = generations(root)
    identity = semantic_index.current_registry_identity(root)

    registry = rederive.read(writer.connection)
    assert (registry.state, registry.category_limit, registry.category_limit_behind) == (rederive.CURRENT, 8, True)
    assert mode.status(root)["registry"] == rederive.CURRENT, "status stays current and answers stay served"
    assert rederive.pending(writer.connection, root) == rederive.READY

    outcomes = settle_to_the_end(root, writer)

    assert outcomes[-1] == rederive.DONE
    assert sorted(derivations) == sorted([LONG_COMPACT, LONG_RICH])
    assert unit_categories(root, LONG_COMPACT) == [NINE]
    assert unit_categories(root, LONG_RICH) == [NINE]
    assert unit_rows(root, SHORT) == short_rows
    assert meta(root, rederive.CATEGORY_LIMIT) == "32"
    assert meta(root, rederive.CATEGORY_LIMIT_PASS) is None
    assert rederive.pending(writer.connection, root) == rederive.IDLE
    # Task 2.3: the limit enters no identity, so no page's generation moved, not even a derived page's.
    pages, units = generations(root)
    assert pages == before[0]
    # The new unit carries its page's unchanged generation, and every other unit row keeps its own.
    assert set(units) == {*before[1], (LONG_COMPACT, dict(pages)[LONG_COMPACT])}
    assert semantic_index.current_registry_identity(root) == identity


def test_a_batch_reads_its_owned_page_bodies_in_one_statement(stored, writer, monkeypatch, derivations):  # noqa: F811
    prefix = f"{NOTES}/Short batch "
    monkeypatch.setattr(rederive, "BATCH_PAGES", 12)
    with monkeypatch.context() as earlier:
        earlier.setattr(semantic_units, "MAX_CATEGORIES", 8)
        write.commit(writer, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "Short lists.", puts=tuple(
            write.PagePut(f"{prefix}{index:02d}.md", HAND_WRITTEN[SHORT]) for index in range(12)
        )))
        with writer.handle.transaction() as tx:
            tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.CATEGORY_LIMIT,))
            tx.execute("INSERT INTO store_meta VALUES (?, ?)", (rederive.CATEGORY_LIMIT_PASS, prefix))

    statements = []
    writer.connection.set_trace_callback(statements.append)
    try:
        assert rederive.settle(stored, writer) == rederive.ADVANCED
    finally:
        writer.connection.set_trace_callback(None)

    body_reads = [sql for sql in statements if "SELECT" in sql and "body" in sql and "store_pages" in sql]
    assert len(body_reads) == 1
    assert not derivations
    assert meta(stored, rederive.CATEGORY_LIMIT_PASS) == f"{prefix}11.md"


def test_a_limit_batch_moves_the_store_revision_only_when_it_derives_a_page(
    derived_under_8, writer, monkeypatch,  # noqa: F811
):
    root = derived_under_8
    monkeypatch.setattr(rederive, "BATCH_PAGES", 1)
    revisions = [rows(root, "SELECT revision FROM store_mode")[0][0]]
    derived: list[list[str]] = []
    original = derive.rederive_pages

    def recording(tx, root_, rels, **keywords):
        derived.append(list(rels))
        return original(tx, root_, rels, **keywords)

    monkeypatch.setattr(derive, "rederive_pages", recording)
    batches = []
    while not batches or batches[-1][0] == rederive.ADVANCED:
        calls = len(derived)
        outcome = rederive.settle(root, writer)
        revisions.append(rows(root, "SELECT revision FROM store_mode")[0][0])
        batches.append((outcome, len(derived) > calls, revisions[-1] - revisions[-2]))

    assert batches[-1][0] == rederive.DONE
    assert {(derived_one, moved) for _outcome, derived_one, moved in batches} == {(True, 1), (False, 0)}
    assert sum(derived_one for _outcome, derived_one, _moved in batches) == 2


@pytest.mark.parametrize("selector", ["tags: [secret]", HEALTH], ids=["tag-rule", "class-rule"])
def test_a_limit_batch_drops_release_decisions_only_when_a_rule_reads_a_class(
    derived_under_8, writer, selector,  # noqa: F811
):
    """A limit batch derives pages, so it can move their classes, as a batch of the full pass can."""
    root = derived_under_8
    restrict_external(root, selector)
    cache = writer.handle.release_cache
    cache.check()
    cache.last_drop = None

    outcomes = settle_to_the_end(root, writer)

    assert outcomes[-1] == rederive.DONE
    assert (cache.last_drop is not None) == (selector == HEALTH), cache.last_drop
    # A history decision made inside the batch is made again after it.
    assert meta(root, rederive.BATCH_REVISION) == str(rows(root, "SELECT revision FROM store_mode")[0][0])


def test_a_store_interrupted_mid_scan_resumes_at_the_cursor_and_derives_each_page_once(
    derived_under_8, writer, derivations, monkeypatch,  # noqa: F811
):
    root = derived_under_8
    paths = domain_paths(root)
    # The first batch ends on the long compact page, so the restarted writer must skip it.
    monkeypatch.setattr(rederive, "BATCH_PAGES", paths.index(LONG_COMPACT) + 1)
    assert rederive.settle(root, writer) == rederive.ADVANCED
    assert meta(root, rederive.CATEGORY_LIMIT_PASS) == LONG_COMPACT
    assert derivations == [LONG_COMPACT]
    assert meta(root, rederive.CATEGORY_LIMIT) is None

    # The cursor lives in the store, so the next batch, on this writer or a restarted one, starts after it.
    monkeypatch.setattr(rederive, "BATCH_PAGES", 32)
    settle_to_the_end(root, writer)

    assert derivations == [LONG_COMPACT, LONG_RICH]
    assert unit_categories(root, LONG_COMPACT) == [NINE] == unit_categories(root, LONG_RICH)
    assert meta(root, rederive.CATEGORY_LIMIT) == "32"
    assert meta(root, rederive.CATEGORY_LIMIT_PASS) is None


def test_a_full_pass_that_ends_records_the_limit_and_owes_no_limit_batch(
    derived_under_8, writer, derivations,  # noqa: F811
):
    root = derived_under_8
    with writer.handle.transaction() as tx:
        tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.REGISTRY_REVISION,))
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (rederive.CATEGORY_LIMIT_PASS, ALPHA))
    assert rederive.read(writer.connection).state == mode.UNKNOWN
    every_page = {path for (path,) in rows(root, "SELECT path FROM store_pages")}

    settle_to_the_end(root, writer)

    assert every_page <= set(derivations), "the full pass derives every stored page"
    assert len(derivations) == len(set(derivations)), "and no limit batch derives one again after it"
    assert meta(root, rederive.CATEGORY_LIMIT) == "32"
    assert meta(root, rederive.CATEGORY_LIMIT_PASS) is None
    assert rederive.read(writer.connection).category_limit_behind is False
    assert unit_categories(root, LONG_COMPACT) == [NINE]


def test_a_file_the_store_does_not_own_with_a_longer_list_is_derived_again(
    stored, writer, derivations, monkeypatch,  # noqa: F811
):
    def publish_outside():
        (stored / OUTSIDE).write_bytes(page("Outside", f"- [{', '.join(NINE)}] The ferry leaves at dawn\n"))
        write.commit(writer, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "publish", refresh=(OUTSIDE,)))

    root = derive_under_8(stored, writer, monkeypatch, then=publish_outside)
    assert OUTSIDE not in {path for (path,) in rows(root, "SELECT path FROM store_pages")}
    assert OUTSIDE in domain_paths(root)
    assert unit_categories(root, OUTSIDE) == [], "under 8 the long line outside the managed root is plain Markdown"

    settle_to_the_end(root, writer)

    assert OUTSIDE in derivations
    assert unit_categories(root, OUTSIDE) == [NINE]
    assert meta(root, rederive.CATEGORY_LIMIT) == "32"


def test_a_full_pass_resumed_from_an_older_build_s_cursor_leaves_the_limit_batches_owed(
    derived_under_8, writer, derivations, monkeypatch,  # noqa: F811
):
    root = derived_under_8
    with writer.handle.transaction() as tx:
        tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.REGISTRY_REVISION,))
    # The older build's first batch of its full pass ends on the long compact page, derived under 8.
    with monkeypatch.context() as earlier:
        earlier.setattr(semantic_units, "MAX_CATEGORIES", 8)
        earlier.setattr(rederive, "BATCH_PAGES", domain_paths(root).index(LONG_COMPACT) + 1)
        assert rederive.settle(root, writer) == rederive.ADVANCED
    older_cursor = json.loads(meta(root, rederive.PASS))
    assert older_cursor["after"] == LONG_COMPACT
    # A build before the limit rose wrote no limit into its cursor.
    del older_cursor["category_limit"]
    with writer.handle.transaction() as tx:
        tx.execute("UPDATE store_meta SET value = ? WHERE key = ?", (json.dumps(older_cursor), rederive.PASS))
    assert unit_categories(root, LONG_COMPACT) == []
    derivations.clear()

    assert settle_to_the_end(root, writer)[-1] == rederive.DONE
    assert meta(root, rederive.CATEGORY_LIMIT) == "8", "the pass records the limit its earliest pages had"
    assert rederive.pending(writer.connection, root) == rederive.READY
    derivations.clear()
    settle_to_the_end(root, writer)

    assert LONG_COMPACT in derivations, "a limit batch derived the page that the older build's pass passed"
    assert unit_categories(root, LONG_COMPACT) == [NINE]
    assert meta(root, rederive.CATEGORY_LIMIT) == "32"
    assert meta(root, rederive.PASS) is None
    assert rederive.pending(writer.connection, root) == rederive.IDLE


def test_migration_records_the_limit_and_clear_drops_both_keys(stored, writer):  # noqa: F811
    assert meta(stored, rederive.CATEGORY_LIMIT) == "32"
    with writer.handle.transaction() as tx:
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (rederive.CATEGORY_LIMIT_PASS, ALPHA))
        rederive.clear(tx)
    assert (meta(stored, rederive.CATEGORY_LIMIT), meta(stored, rederive.CATEGORY_LIMIT_PASS)) == (None, None)


def test_the_new_unit_gets_its_vector_and_no_other_page_s_vectors_change(
    stored, writer, monkeypatch,  # noqa: F811
):
    store_vectors.install_encoder(monkeypatch)
    # The older build's vector drain embedded the pages under 8 too.
    root = derive_under_8(stored, writer, monkeypatch, then=lambda: store_vectors.catch_up(stored))
    chunks, units, stamps = store_vectors.sidecar_state(root)
    assert LONG_COMPACT not in dict(units), "under 8 the long compact page holds no unit to embed"

    settle_to_the_end(root, writer)
    drained = store_vectors.catch_up(root)

    after_chunks, after_units, after_stamps = store_vectors.sidecar_state(root)
    assert dict(after_units)[LONG_COMPACT] == 1
    assert drained.embedded == 2, "only the two derived pages are embedded again"
    untouched = {LONG_COMPACT, LONG_RICH}
    assert [row for row in after_chunks if row[0] not in untouched] == [row for row in chunks if row[0] not in untouched]
    assert [row for row in after_units if row[0] not in untouched] == [row for row in units if row[0] not in untouched]
    assert [row for row in after_stamps if row[0] not in untouched] == [row for row in stamps if row[0] not in untouched]
    hits = store_vectors.index_of(root).search_semantic_units(
        store_vectors.Encoder()(["harbour gate stays shut at night"], is_query=True)[0], 5,
    )
    assert LONG_COMPACT in {hit.parent_path for hit in hits}, "the new unit is reachable by meaning search"
