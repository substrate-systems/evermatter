"""When a twin of the saves comparison is read: only once the store thread has published every view that it can.

The thread publishes views in turns that end by time, and after two passes it goes on only when a save wakes it or its
retry interval is over. A twin that is read earlier holds views that a later step publishes, another one in each twin, and
the comparison then names differences that no save made.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from write_conformance import child, pending_views

from evermatter.collection_store import capability, runtime

HISTORY = "Records/tides/_history/{}.md"


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A store with three history pages that wait for the store thread, in a vault that publishes its views."""
    file = tmp_path / "collections.sqlite"
    with closing(sqlite3.connect(file)) as conn:
        conn.execute("CREATE TABLE projection_state(path TEXT PRIMARY KEY, kind TEXT, state TEXT)")
        conn.executemany("INSERT INTO projection_state VALUES (?, 'history', 'pending')", [(HISTORY.format(n),) for n in range(3)])
        conn.execute("INSERT INTO projection_state VALUES ('Records/tides/_collection.md', 'manifest', 'current')")
        conn.commit()
    monkeypatch.setattr(capability, "views_published", lambda _root=None: True)
    return file


def _publish(store: Path, count: int) -> None:
    with closing(sqlite3.connect(store)) as conn:
        conn.execute("UPDATE projection_state SET state = 'current' WHERE path IN "
                     "(SELECT path FROM projection_state WHERE state = 'pending' AND path LIKE 'Records/tides/%' ORDER BY path LIMIT ?)", (count,))
        conn.commit()


@contextmanager
def _thread(vault: Path, store: Path, monkeypatch: pytest.MonkeyPatch, *, each_pass: int) -> Iterator[SimpleNamespace]:
    """The part of a store thread that the wait reads: it has made its two passes, and it makes two more whenever it is
    woken as a save wakes it, the first of which publishes ``each_pass`` views."""
    server = SimpleNamespace(
        _condition=threading.Condition(), _views_owed=False, _views_after=None, _views_passes=2,
        _ticks={"views": time.monotonic() + runtime.IMPORT_RETRY_SECONDS}, woken=0,
    )
    server._wake_views = lambda: runtime.StoreServer._wake_views(server)
    over = threading.Event()

    def serve() -> None:
        while not over.is_set():
            with server._condition:
                server._condition.wait(0.01)
                due = server._views_owed and server._ticks["views"] <= time.monotonic()
                if due:
                    server._views_owed = False
            if due:
                server.woken += 1
                _publish(store, each_pass)
                with server._condition:
                    server._views_passes = 2
                    server._ticks["views"] = time.monotonic() + runtime.IMPORT_RETRY_SECONDS

    monkeypatch.setitem(runtime._SERVERS, vault.resolve(), server)
    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    try:
        yield server
    finally:
        over.set()
        worker.join(10)


def _looks(store: Path, vault: Path, seconds: float) -> None:
    """The wait of a twin before its first step and after each one, with no other work owed and no file that moves."""
    still = SimpleNamespace(signs=lambda _places: {})
    asyncio.run(child._quiet(still, store, vault, SimpleNamespace(owed=lambda: False), seconds))


@pytest.fixture
def no_other_work(monkeypatch: pytest.MonkeyPatch) -> None:
    from read_conformance import coordinator

    monkeypatch.setattr(coordinator, "owed", lambda _store, _vault: {})


def test_a_view_whose_path_can_never_be_written_is_not_waited_for(store: Path) -> None:
    with closing(sqlite3.connect(store)) as conn:
        conn.execute("INSERT INTO projection_state VALUES ('Records/ends with a dot./_history/1.md', 'history', 'pending')")
        conn.commit()
    assert pending_views.pending(store) == 3
    _publish(store, 3)
    assert pending_views.pending(store) == 0


def test_a_vault_that_publishes_no_views_owes_none(store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(capability, "views_published", lambda _root=None: False)
    assert pending_views.owed(store, tmp_path) == {}


def test_the_thread_is_asked_for_its_next_pass_only_when_it_has_stopped(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A thread that is woken in the middle of a pass starts the pass anew, and a busy store then never ends one."""
    server = SimpleNamespace(_condition=threading.Condition(), _views_owed=False, _views_after="a/path", _views_passes=0,
                             _ticks={"views": time.monotonic() + 30})
    server._wake_views = lambda: runtime.StoreServer._wake_views(server)
    monkeypatch.setitem(runtime._SERVERS, tmp_path.resolve(), server)
    for under_way in ({"_views_after": "a/path", "_views_passes": 2}, {"_views_after": None, "_views_passes": 1},
                      {"_views_after": None, "_views_passes": 2, "_views_owed": True}):
        vars(server).update({"_views_owed": False, **under_way})
        before = dict(vars(server))
        assert not pending_views.go_on(tmp_path)
        assert vars(server) == before
    vars(server).update(_views_owed=False, _views_after=None, _views_passes=2)
    assert pending_views.go_on(tmp_path)
    assert server._views_owed and server._views_passes == 0 and server._ticks["views"] <= time.monotonic()


@pytest.mark.usefixtures("no_other_work")
def test_the_first_step_waits_until_every_view_is_published(store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each pass of the thread publishes one view, so two passes leave some pending. The wait asks for the passes that the
    thread would make only after its retry interval, which is longer than the wait."""
    with _thread(tmp_path, store, monkeypatch, each_pass=1) as server:
        _looks(store, tmp_path, runtime.IMPORT_RETRY_SECONDS / 2)
        assert pending_views.pending(store) == 0
        assert server.woken == 3


@pytest.mark.usefixtures("no_other_work")
def test_views_that_stay_pending_end_the_run_with_their_number_and_the_time(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _thread(tmp_path, store, monkeypatch, each_pass=0) as server, \
            pytest.raises(child.NotQuiet, match=r"after 1 s the store owes \{'pending views': 3\}"):
        _looks(store, tmp_path, 1)
    assert server.woken > 1


@pytest.mark.usefixtures("no_other_work")
def test_a_view_that_a_save_leaves_pending_is_published_before_the_step_is_read(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A save marks the history page of its collection, and the thread has made its two passes long before."""
    with _thread(tmp_path, store, monkeypatch, each_pass=3) as server:
        _looks(store, tmp_path, 10)
        woken = server.woken
        with closing(sqlite3.connect(store)) as conn:
            conn.execute("UPDATE projection_state SET state = 'pending' WHERE path = ?", (HISTORY.format(1),))
            conn.commit()
        _looks(store, tmp_path, 10)
        assert pending_views.pending(store) == 0 and server.woken == woken + 1


def _twin(opening: dict, *changes: dict, **more: bool) -> dict:
    return {"opening": opening, "steps": [{"changed": changed} for changed in changes], **more}


def test_a_row_that_one_twin_alone_changed_starts_in_the_other_as_it_was_recorded() -> None:
    """A twin that reads only what each step changes holds the opening of no other row. The judge once took the row for
    absent in the twin that left it alone, and named a difference in a state that both were copied from."""
    from write_conformance import score
    from write_conformance.image import STORE, Address

    one, other, made = (Address(STORE, "projection_state", (HISTORY.format(n),)) for n in range(3))
    was, now = ("history", "pending"), ("history", "current")
    reference = _twin({one: was}, {one: now}, {made: now}, captured=True)
    candidate = _twin({other: was}, {other: now, made: now}, captured=True)
    assert score._openings(reference, candidate) == ({one: was, other: was}, {other: was, one: was})
    # A row that a twin made was not there before, so the other twin's opening of it is not this one's.
    candidate["opening"][made] = was
    ours, theirs = score._openings(reference, candidate)
    assert made not in ours and theirs[made] == was
    # The record of a run on a real store that was written before the twin said how it reads.
    del reference["captured"], candidate["captured"]
    assert score._openings(reference | {"real": True}, candidate | {"real": True}) == (ours, theirs)
    # A whole image lacks no row: one that is absent from it is absent from the twin.
    assert score._openings(reference | {"real": False}, candidate | {"real": False}) == (reference["opening"], candidate["opening"])
    assert score._openings(reference | {"captured": True}, candidate | {"captured": False})[0] == reference["opening"]
