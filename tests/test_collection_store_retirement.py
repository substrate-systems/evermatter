"""Whether the store holds a retired collection: the answer follows every commit, and is worked out once for each."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from test_collection_store_writer import store as store  # noqa: F401 - the fixture, by name
from test_restructure import WHY, make_store_work
from test_restructure_identity import other

from evermatter import structured_collections as collections
from evermatter.collection_store import connection, retirement
from evermatter.collection_store.writer import CollectionWriter

RETIRE, RESTORE = [{"step": "retire"}], [{"step": "restore"}]


@pytest.fixture
def look(store, monkeypatch):  # noqa: F811
    """Whether a collection is retired, and how many manifests that look read. ``look.path`` is the store it reads."""
    monkeypatch.setattr(retirement, "_known", None)
    monkeypatch.setattr(connection, "store_path", lambda _root: looked.path)
    read, lifecycle_of = [], collections.lifecycle_of
    monkeypatch.setattr(collections, "lifecycle_of", lambda text: read.append(text) or lifecycle_of(text))

    def looked():
        read.clear()
        return retirement.any_retired(store.root), len(read)

    looked.path = store.handle.path
    return looked


def copied(source, target):
    with closing(sqlite3.connect(source)) as held, closing(sqlite3.connect(target)) as copy:
        held.backup(copy)
    return target


def test_each_look_sees_the_last_commit_and_reads_only_a_manifest_that_is_new(store, look):  # noqa: F811
    """Catches a scan for each read, and an answer that outlives a retirement or a restore."""
    work = make_store_work(store)
    spare = other(store, "rows")
    assert [look(), look()] == [(False, 2), (False, 0)]
    work.append({"title": "d", "count": 6})
    assert look() == (False, 0)
    spare.restructure(steps=RETIRE)
    assert [look(), look()] == [(True, 1), (True, 0)]
    work.append({"title": "e", "count": 7})
    assert look() == (True, 0), "a commit of another collection changes nothing about this one"
    work.restructure(steps=RETIRE)
    spare.restructure(steps=RESTORE)
    assert look() == (True, 2)
    work.restructure(steps=RESTORE)
    assert look() == (False, 1)


def test_a_store_that_went_back_is_looked_at_afresh(store, look, tmp_path):  # noqa: F811
    """Catches an answer kept from a commit that the store no longer has, also when it counts as far again."""
    work = make_store_work(store)
    earlier = copied(store.handle.path, tmp_path / "earlier.sqlite")
    onward = copied(store.handle.path, tmp_path / "onward.sqlite")
    with connection.open_writer(onward, lease_check=lambda: True) as handle:
        CollectionWriter(store.root, handle).append_record(
            work.collection_id, item={"title": "d", "count": 6}, why=WHY)
    work.restructure(steps=RETIRE)
    for path in (earlier, onward):
        look.path = store.handle.path
        assert look()[0] is True
        look.path = path
        assert look() == (False, 1)


def test_an_older_snapshot_answers_for_itself_and_leaves_the_later_answer_right(store, look):  # noqa: F811
    """Catches a read that takes the answer of a commit it does not see, and one that puts its own over a later one."""
    work = make_store_work(store)
    with connection.store_reader(store.handle.path) as reader:
        reader.execute("BEGIN")
        assert retirement.any_retired(store.root, reader) is False
        work.restructure(steps=RETIRE)
        assert look()[0] is True
        assert retirement.any_retired(store.root, reader) is False
        assert look()[0] is True
        reader.execute("ROLLBACK")


def test_a_look_that_fails_is_no_answer_and_is_not_kept(store, look, monkeypatch, tmp_path):  # noqa: F811
    """Catches a manifest that nobody could read counted as one in use, for this read or for the next."""
    make_store_work(store)

    def unread(_text):
        raise collections.CollectionError("INVALID_COLLECTION", "no lifecycle")

    with monkeypatch.context() as patch:
        patch.setattr(collections, "lifecycle_of", unread)
        for _ in range(2):
            with pytest.raises(collections.CollectionError):
                look()
    assert look() == (False, 1)
    with pytest.raises(collections.CollectionError):
        collections.lifecycle_of("---\ntype: collection\n---\n")
    look.path = tmp_path / "none.sqlite"
    assert look() == (False, 0), "a vault without a store has no collection in it"


def test_a_field_set_aside_counts_as_well(store, look):  # noqa: F811
    """The engine's recall reads a manifest without the mark of a retired field, so it would show that field's values."""
    work = make_store_work(store)
    assert look()[0] is False
    work.restructure(steps=[{"step": "retire_field", "field": "count"}])
    assert look()[0] is True
    work.restructure(steps=[{"step": "restore_field", "field": "count"}])
    assert look()[0] is False
