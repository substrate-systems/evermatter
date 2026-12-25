"""A search's rows are fetched into memory beside it, and its answer never depends on that."""

from __future__ import annotations

import time

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401

from evermatter import commands
from evermatter.collection_store import connection, runtime
from evermatter.epistemic_graph import derived_edge_sql
from evermatter.vault_store import read_ahead, write

NOTES = "Knowledge Base/Notes/Insights"
PATHS = [f"{NOTES}/Harbour {number}.md" for number in range(20)]


def settled():
    deadline = time.monotonic() + 30
    while read_ahead._running and time.monotonic() < deadline:
        time.sleep(0.01)
    assert read_ahead._running == 0


@pytest.fixture
def pool(served, writer, monkeypatch):  # noqa: F811
    """A stored vault of linked pages with the pool that its serving process would lend."""
    puts = tuple(
        write.PagePut(path, f"---\ntype: insight\n---\n# Harbour {number}\n\nThe tide clock.\n\n## Relations\n"
                  f"- supports [[{PATHS[number - 1][:-3]}]]\n".encode())
        for number, path in enumerate(PATHS)
    )
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "seed", puts=puts))
    readers = connection.AheadPool(connection.store_path(served))
    monkeypatch.setattr(runtime, "ahead_pool", lambda root, path: readers)
    yield readers
    settled()
    readers.close()


def test_every_key_is_read_once_and_nothing_fails(served, pool, monkeypatch):  # noqa: F811
    read, failed = [], []
    monkeypatch.setattr(read_ahead, "_report", failed.append)
    real = read_ahead._read
    monkeypatch.setattr(read_ahead, "_read", lambda pool, sql, part: (read.extend(part), real(pool, sql, part)))
    read_ahead.start(served, set(PATHS), read_ahead.RANKING_ROWS, *read_ahead.GRAPH_EDGES)
    settled()
    assert sorted(read) == sorted(PATHS)
    assert failed == []
    assert 0 < len(pool._idle[False]) <= read_ahead.READERS


def test_a_search_reads_its_ranking_rows_ahead(served, pool, monkeypatch):  # noqa: F811
    started = []
    real = read_ahead.start
    monkeypatch.setattr(read_ahead, "start", lambda root, keys, *sql: (started.append(sql), real(root, keys, *sql)))
    failed = []
    monkeypatch.setattr(read_ahead, "_report", failed.append)
    hits = commands.op_find(served, query="tide clock harbour", limit=5)
    settled()
    assert failed == []
    assert len(hits) == 5
    assert (read_ahead.RANKING_ROWS,) in started
    # The search leaves out the edges that come from Entity names, so the readers do too.
    left_out = f" WHERE NOT {derived_edge_sql('e')}"
    assert tuple(sql + left_out for sql in read_ahead.GRAPH_EDGES) in started


def test_readers_that_fail_change_no_answer_and_are_reported_once(served, pool, monkeypatch, caplog):  # noqa: F811
    expected = [hit["path"] for hit in commands.op_find(served, query="tide clock", limit=8)]
    settled()

    def refuse(**_kwargs):
        raise connection.CollectionStoreError("COLLECTION_STORE_ABSENT", "gone")

    monkeypatch.setattr(pool, "lend", refuse)
    monkeypatch.setattr(read_ahead, "_reported", set())
    assert [hit["path"] for hit in commands.op_find(served, query="clock tide", limit=8)] == expected
    settled()
    assert [record.args[0] for record in caplog.records if record.name == read_ahead.log.name] == ["COLLECTION_STORE_ABSENT"]


def test_a_second_search_does_not_wait_for_the_readers_of_the_first(served, pool, monkeypatch):  # noqa: F811
    submitted = []
    monkeypatch.setattr(read_ahead._EXECUTOR, "submit", lambda *args: submitted.append(args))
    read_ahead.start(served, PATHS, read_ahead.RANKING_ROWS)
    first = len(submitted)
    read_ahead.start(served, PATHS, read_ahead.RANKING_ROWS)
    assert first == read_ahead.READERS == len(submitted)
    read_ahead._finished(first)


def test_a_process_that_serves_no_vault_opens_no_reader(served, monkeypatch):  # noqa: F811
    monkeypatch.setattr(read_ahead._EXECUTOR, "submit", lambda *args: pytest.fail("a reader was started"))
    read_ahead.start(served, PATHS, read_ahead.RANKING_ROWS)
