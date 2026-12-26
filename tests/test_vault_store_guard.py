"""The authorizer of the vault store's plain readers, in record mode.

OpenSpec join-page-visibility-in-the-store, D9 and task 2.5. The registered reads run under it in
`test_vault_store_read_surface.py`; the table registry has its own module (`test_vault_store_table_registry.py`).
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_admitted_view import settle
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, IDENTITY, restrict_external
from test_vault_store_scope_sets import OPEN, SECRET, commit, page

from evermatter import lexstore, memory_refs, request_budget
from evermatter import vault as vault_module
from evermatter.collection_store import connection
from evermatter.governance import trusted_views
from evermatter.governance.principal import request_scope
from evermatter.vault_store import derivation, governed_views, read, store_guard


@pytest.fixture(scope="module")
def empty_store(tmp_path_factory):
    """A store file that its writer created and holds no page: enough for the statements that need none."""
    path = tmp_path_factory.mktemp("guard") / "collections.sqlite"
    connection.open_writer(path, lease_check=lambda: True).close()
    return path


@pytest.mark.parametrize("statement", [
    "PRAGMA user_version=7",
    "PRAGMA query_only=OFF",
    "CREATE TEMP TABLE leak(path TEXT)",
    "CREATE TEMP VIEW leak AS SELECT path FROM store_pages",
    "ATTACH DATABASE ':memory:' AS other",
])
def test_a_plain_reader_refuses_a_pragma_that_writes_ddl_and_attach(empty_store, statement):
    """Defect: a reader that rewrites its own protection (a view of its own, a second database, a lifted query_only)."""
    with closing(connection.open_reader(empty_store)) as reader:
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            reader.execute(statement)


@pytest.mark.parametrize("opening", ["reader", "pool", "budget"])
def test_each_way_to_open_a_plain_reader_guards_it(empty_store, opening):
    """Defect: a reader that opens another way and carries no guard, or whose own setup the guard refuses."""
    pool = connection.ReaderPool(empty_store)
    with {
        "reader": lambda: closing(connection.open_reader(empty_store)),
        "pool": lambda: pool.lend(head=False),
        "budget": lambda: connection._budgeted_reader(
            empty_store, head=False, oldest=0, checkpoint=_Checkpoint(),
        ),
    }[opening]() as reader:
        reader.execute("SELECT 1").fetchall()
        reader.execute("PRAGMA table_info(store_pages)").fetchall()
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            reader.execute("PRAGMA user_version=7")
    pool.close()


class _Checkpoint(request_budget.ReadCheckpoint):
    """The checkpoint of a request that lets its store readers wait for a brief lock."""

    waits_for_store_locks = True

    def __init__(self):
        super().__init__(request_budget.RequestBudget(seconds=60), bound_store_reads=True)


def test_one_read_lends_its_reader_again_and_the_reader_sees_the_latest_commit(tmp_path):
    """Defect: each lend of one read paid a fresh open, or a reader lent again kept its earlier lend's snapshot."""
    path = tmp_path / "collections.sqlite"
    store_writer = connection.open_writer(path, lease_check=lambda: True)
    try:
        with connection.read_readers():
            with connection._budgeted_reader(path, head=False, oldest=0, checkpoint=_Checkpoint()) as first:
                before = first.execute("SELECT count(*) FROM store_meta").fetchone()[0]
            store_writer.connection.execute("INSERT INTO store_meta(key, value) VALUES ('a_later_commit', '1')")
            with connection._budgeted_reader(path, head=False, oldest=0, checkpoint=_Checkpoint()) as second:
                after = second.execute("SELECT count(*) FROM store_meta").fetchone()[0]
        assert second is first
        assert after == before + 1
        with pytest.raises(sqlite3.ProgrammingError):
            first.execute("SELECT 1")  # the read closed it as it ended
    finally:
        store_writer.close()


@pytest.mark.parametrize("lend", [connection.head_reader, connection.ownership_reader])
def test_budgeted_proofs_reuse_only_idle_readers_and_see_new_commits(tmp_path, lend):
    path = tmp_path / "collections.sqlite"
    with connection.open_writer(path, lease_check=lambda: True) as handle:
        with request_budget.checking(_Checkpoint()), connection.read_readers(handle.readers), lend(path) as first:
            first.execute("BEGIN")
            before = first.execute("SELECT count(key) FROM store_meta").fetchone()[0]
        handle.connection.execute("INSERT INTO store_meta(key, value) VALUES ('later_commit', '1')")
        with request_budget.checking(_Checkpoint()), connection.read_readers(handle.readers), lend(path) as second:
            assert second is first
            assert second.execute("SELECT count(key) FROM store_meta").fetchone()[0] == before + 1
            if lend is connection.head_reader:
                with pytest.raises(sqlite3.DatabaseError):
                    second.execute("SELECT path FROM store_pages")
            else:
                governed_views.bind(second, object())
        with request_budget.checking(_Checkpoint()), connection.read_readers(handle.readers), lend(path) as last:
            if lend is connection.ownership_reader:
                assert last is not second
                assert governed_views.bound(last) is None
    with pytest.raises(sqlite3.ProgrammingError):
        last.execute("SELECT 1")


@pytest.mark.skipif(os.name == "nt", reason="Windows refuses to replace an open store file")
@pytest.mark.parametrize("lend", [connection.head_reader, connection.ownership_reader, connection.store_reader])
def test_a_budgeted_reader_follows_a_replaced_store_file(tmp_path, lend):
    path = tmp_path / "collections.sqlite"
    donor = tmp_path / "replacement.sqlite"
    connection.open_writer(path, lease_check=lambda: True).close()
    with connection.open_writer(donor, lease_check=lambda: True) as replacement:
        replacement.connection.execute("INSERT INTO store_meta(key, value) VALUES ('replacement', 'yes')")
    with closing(connection.ReaderPool(path)) as pool, request_budget.checking(_Checkpoint()):
        with connection.read_readers(pool), lend(path) as first:
            pass
        with connection.read_readers(pool), lend(path) as warm:
            assert warm is first
        donor.replace(path)
        with connection.read_readers(pool), lend(path) as fresh:
            assert fresh is not warm
            assert fresh.execute("SELECT value FROM store_meta WHERE key='replacement'").fetchone()[0] == "yes"


def test_a_reader_left_with_a_governed_view_bound_is_not_lent_again(empty_store):
    """Defect: a borrower that left its caller's admitted view bound handed that view to the read's next lend."""
    with connection.read_readers():
        with connection._budgeted_reader(empty_store, head=False, oldest=0, checkpoint=_Checkpoint()) as first:
            governed_views.bind(first, object())
        with connection._budgeted_reader(empty_store, head=False, oldest=0, checkpoint=_Checkpoint()) as second:
            assert governed_views.bound(second) is None
    assert second is not first


def test_a_catalogue_query_under_a_request_budget_answers_on_a_guarded_reader(stored, writer):  # noqa: F811
    """Defect: the guard refuses the lock-wait setting that a budgeted catalogue query makes, so the read answers stale."""
    commit(writer, {OPEN: page("title: Open\ntype: note\n")})
    token = request_budget.set_current(request_budget.RequestBudget(seconds=50))
    try:
        with read.request_snapshot(stored), lexstore.stopping_at_budget():
            result = lexstore.get_store(stored)._serve_store_catalog(  # noqa: SLF001 - the store-mode catalogue door
                lambda conn: conn.execute(
                    f"SELECT count(*) FROM {lexstore.lexical_source(conn, 'pages')}"
                ).fetchone()[0],
                "catalogue count",
            )
    finally:
        request_budget.reset_current(token)
    assert result is not None and result.readiness.status == "available"
    assert result.value >= 1


def test_a_statement_over_the_governed_views_passes_and_a_cte_named_like_one_is_refused(stored, writer):  # noqa: F811
    """Defect: a guard that refuses counts and recursive walks over the views, or lets a CTE stand in for one."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {OPEN: page("title: Open\ntype: note\n"), SECRET: page("title: Secret\ntags: [secret]\n")})
    settle(stored, writer)

    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        views = snapshot.governed()
        walked = views.execute(
            "WITH RECURSIVE step(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM step WHERE n < 3) "
            "SELECT count(*) FROM step, named_pages"
        ).fetchone()[0]
        released = {path for (path,) in views.execute("SELECT path FROM released_pages")}
        named_count = views.execute("SELECT count(*) FROM named_pages").fetchone()[0]
        with pytest.raises(sqlite3.DatabaseError, match="store_pages.path is prohibited"):
            views.execute(
                "WITH named_pages AS (SELECT path, 3 AS level FROM store_pages) SELECT path FROM named_pages"
            ).fetchall()

    assert OPEN in released and SECRET not in released
    assert walked == 3 * named_count


def test_a_protected_read_outside_a_governed_view_is_recorded_and_still_answers(stored, writer):  # noqa: F811
    """Defect: a reader of a protected table, or a count or existence test over one, that no run reports, so the
    list of readers to convert is wrong."""
    commit(writer, {OPEN: page("title: Open\ntype: note\n")})
    settle(stored, writer)

    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        views = snapshot.governed()
        trusted = trusted_views.name(views, "store_pages")
        direct = "SELECT path FROM store_pages"
        views.execute(direct).fetchall()  # prepared before the recording starts, as a pooled reader keeps it

        def recorded(statement):
            with store_guard.recording() as found:
                rows = views.execute(statement).fetchall()
            return found, rows

        found, answered = recorded(direct)
        assert (OPEN,) in answered
        assert found == [("store_pages", None)]
        for statement in ("SELECT count(*) FROM store_pages", "SELECT EXISTS (SELECT 1 FROM store_pages)"):
            assert recorded(statement)[0] == [("store_pages", None)], statement
        for statement in (
            "SELECT path, level FROM named_pages", "SELECT count(*) FROM named_pages",
            f'SELECT path, body FROM "{trusted}"', f'SELECT count(*) FROM "{trusted}"', "SELECT name FROM sqlite_master",
        ):
            assert recorded(statement)[0] == [], statement


def test_a_denied_table_refuses_a_direct_read_and_the_views_still_read_it(stored, writer, monkeypatch):  # noqa: F811
    """Defect: the production switch that does nothing, lets a count through, or also refuses the views' own reads."""
    commit(writer, {OPEN: page("title: Open\ntype: note\n")})
    settle(stored, writer)

    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        # The admitted view builds itself with plain reads of protected tables until task 2.6 gives them trusted views.
        views = snapshot.governed()
        monkeypatch.setattr(store_guard, "DENIED", frozenset({"store_pages"}))
        with pytest.raises(sqlite3.DatabaseError, match="store_pages.path is prohibited"):
            views.execute("SELECT path FROM store_pages").fetchall()
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            views.execute("SELECT count(*) AS total FROM store_pages").fetchall()
        trusted = trusted_views.name(views, "store_pages")
        assert (OPEN,) in views.execute("SELECT path FROM named_pages").fetchall()
        assert (OPEN,) in views.execute(f'SELECT path FROM "{trusted}"').fetchall()
        assert views.execute("SELECT count(*) FROM named_pages").fetchone()[0] >= 1
        assert views.execute(f'SELECT count(*) FROM "{trusted}"').fetchone()[0] >= 1


def test_each_denied_family_refuses_a_direct_read_and_its_trusted_source_reads(stored, writer):  # noqa: F811
    """Defect: a graph, unit, relationship or lexical table that a restricted caller's request reads outside a governed
    view or a trusted source, or a trusted source that cannot read the table it stands for."""
    commit(writer, {OPEN: page("title: Open\ntype: note\n")})
    settle(stored, writer)

    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        views = snapshot.governed()
        for table in sorted(store_guard.DENIED):
            with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
                views.execute(f"SELECT count(*) FROM {table}").fetchall()
            views.execute(f'SELECT count(*) FROM "{trusted_views.name(views, table)}"').fetchall()


def test_pending_identity_and_inbound_checks_use_trusted_page_reads(stored, writer, monkeypatch):  # noqa: F811
    commit(writer, {
        OPEN: f"---\ntitle: Open\nexomem_id: {IDENTITY}\n---\n[[{SECRET[:-3]}]]\n".encode(),
        SECRET: page("title: Target\n"),
    })
    with writer.handle.transaction() as tx:
        derivation.enqueue(tx, [OPEN], [], 1, "2000-01-01T00:00:00Z")
        tx.execute("UPDATE store_derivation_queue SET attempts = 1 WHERE path = ?", (OPEN,))
    monkeypatch.setattr(store_guard, "DENIED", frozenset({"store_pages"}))
    with read.request_snapshot(stored), read.snapshot(stored) as snapshot, store_guard.recording() as recorded:
        assert memory_refs.ReferenceIndex(stored).resolve(IDENTITY) == OPEN
        inbound = vault_module.store_inbound_wikilinks(snapshot.connection, [SECRET])
        assert {link.path for link in inbound[SECRET]} == {OPEN}
    assert recorded == []


def test_no_trusted_view_exists_for_a_table_that_no_reader_needs_whole(empty_store):
    """Defect: a name that is handed out for a view that the connection never created."""
    with closing(connection.open_reader(empty_store)) as reader, pytest.raises(trusted_views.TrustedViewMissing):
        trusted_views.name(reader, "store_meta")


def test_a_governed_reader_creates_every_view_each_under_its_own_random_name(empty_store):
    """Defect: an install that leaves a view out, or that names two views from one random draw."""
    with closing(connection._connect(f"{empty_store.as_uri()}?mode=ro", uri=True)) as conn:
        governed_views.install(conn)
        slot = conn.governed_slot
        created = {name for (name,) in conn.execute("SELECT name FROM sqlite_temp_master WHERE type = 'view'")}
        random_names = [slot.inner, *slot.trusted.values(), *slot.derived.values()]
        assert created == {*random_names, *governed_views.PUBLIC_VIEWS}
        assert len({name.split("_")[1] for name in random_names}) == len(random_names)
