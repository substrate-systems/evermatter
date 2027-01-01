"""A start of the service, and the first save after it, write only the history pages that no longer hold their render."""

import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from test_collection_store_history import _append, _correct
from test_collection_store_idle_background import (  # noqa: F401 - the fixture is used by name
    idle_service,
    rows,
)
from test_collection_store_s1_gate import ROW, _until
from test_collection_store_service import call
from test_collection_store_writer import (  # noqa: F401 - the fixture is used by name
    CID,
    create,
    manifest_text,
    store,
)
from test_governance_egress import write_broken_policy

from evermatter import writer_lease
from evermatter.collection_store import connection, history, runtime, views
from evermatter.collection_store.writer import CollectionWriter

FOLDER = "Knowledge Base/Records/Work"
HISTORY = "SELECT path,state FROM projection_state WHERE kind='history' ORDER BY path"
LATER_ID = "33333333-3333-4333-8333-333333333333"
EVENTS = 42  # with two entries a page: the main page and 20 numbered pages


@pytest.fixture
def stopped(idle_service, monkeypatch):  # noqa: F811
    """A stopped service whose history fills the main page and two numbered pages, all written and confirmed."""
    monkeypatch.setattr(history, "MAIN_ENTRIES", 2)
    monkeypatch.setattr(history, "PAGE_ENTRIES", 3)
    root = idle_service.root
    done = call(root, "record_memory", action="append", collection=CID, item={"title": "Lamp", "count": 1},
                item_key=ROW, why="first count")
    for count in range(2, 6):
        done = call(root, "record_memory", action="update", collection=CID, item_key=ROW, changes={"count": count},
                    why=f"count {count}", expected_container_hash=done["after_container_hash"],
                    expected_item_version=done["after_item_hash"])
    server = runtime._server(root)
    _until(lambda: "count 5" in read(root, "_history.md") and server._history_policy is not None
           and len(rows(root, HISTORY)) == 3 and not server._views_owed
           and rows(root, "SELECT count(*) FROM projection_state WHERE state!='current'") == [(0,)])
    idle_service.stop()
    idle_service.last = done
    return idle_service


@pytest.fixture
def holds(monkeypatch):
    """Each write transaction from here on, with the history pages that it renders and the events that it reads."""
    found, here = [], threading.local()
    transaction, render, transactions = connection.WriterConnection.transaction, history._render, history.transactions

    @contextmanager
    def held(handle, **kwargs):
        here.hold = SimpleNamespace(pages=[], events=0)
        found.append(here.hold)
        try:
            with transaction(handle, **kwargs) as conn:
                yield conn
        finally:
            here.hold = None

    def rendered(content, navigation):
        if getattr(here, "hold", None) is not None:
            here.hold.pages.append([event["why"] for event in content])
        return render(content, navigation)

    def read_events(*args, **kwargs):
        for event in transactions(*args, **kwargs):
            if getattr(here, "hold", None) is not None:
                here.hold.events += 1
            yield event

    monkeypatch.setattr(connection.WriterConnection, "transaction", held)
    monkeypatch.setattr(history, "_render", rendered)
    monkeypatch.setattr(history, "transactions", read_events)
    return found


@pytest.fixture
def reopened(store, monkeypatch):  # noqa: F811
    """A new writer of a store whose history pages are all written and confirmed, before its first save.

    A second collection sorts after the first one, and the writer keeps the history window of one collection."""
    monkeypatch.setattr(history, "MAIN_ENTRIES", 2)
    monkeypatch.setattr(history, "PAGE_ENTRIES", 2)
    monkeypatch.setattr(history, "MAX_READER_WINDOWS", 1)
    create(store)
    store.create_collection("Knowledge Base/Records/Zeta/_collection.md",
                            manifest_text().replace(CID, LATER_ID).replace("title: Work", "title: Zeta"),
                            why="a collection that sorts after Work", scaffold=False)
    _append(store)
    for count in range(2, EVENTS):
        _correct(store, count)
    publish(store, limit=16)
    path, root = store.handle.path, store.root
    store.handle.close()
    with connection.open_writer(path, lease_check=lambda: True) as handle:
        yield CollectionWriter(root, handle)


def publish(writer, *, limit):
    """Publish every pending view, ``limit`` paths in each hold. The service's own loop takes one."""
    after = None
    for _ in range(10 * EVENTS):
        after = writer.reconcile_views(limit=limit, after=after, pending_only=True)["next_path"]
        if not writer.connection.execute("SELECT 1 FROM projection_state WHERE state='pending'").fetchone():
            return
    raise AssertionError("the views stay pending")


def compare(writer):
    """Compare the published history pages as a start of the service does."""
    after = "", ""
    while after is not None:
        stale, after = writer.stale_history_pages(after, limit=16)
        if stale:
            writer.queue_history_pages(stale)


def numbered(writer, number):
    return writer.root / history.page_path(writer._projection_manifest(CID), number)


def read(root, name):
    try:
        return (root / FOLDER / name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def start(service, monkeypatch):
    """Start the service again and wait for its first pass over the history pages; the pages it visited to write."""
    visited, visit = [], CollectionWriter.reconcile_views

    def counted(writer, **kwargs):
        result = visit(writer, **kwargs)
        visited.append(result["examined"])
        return result

    monkeypatch.setattr(CollectionWriter, "reconcile_views", counted)
    service.manager = writer_lease.start_server_lifecycle()
    _until(lambda: service.manager.status().get("collection_store", {}).get("status") == "admitted")
    server = runtime._server(service.root)
    _until(lambda: server._history_policy is not None)
    return server, visited


def settled(service, server):
    _until(lambda: not server._views_owed
           and rows(service.root, "SELECT count(*) FROM projection_state WHERE state='pending'") == [(0,)])


def test_a_start_writes_no_history_page_that_is_current(stopped, monkeypatch):
    """Defect: every start writes all history pages again, one commit each, and each commit makes the kept reads
    stale, so every request is slow until the last page is written."""
    before = rows(stopped.root, HISTORY)
    _, visited = start(stopped, monkeypatch)
    assert sum(visited) == 0
    assert rows(stopped.root, HISTORY) == before and len(before) == 3


def test_a_start_repairs_what_changed_while_no_service_ran(stopped, monkeypatch):
    """Defect: a start that trusts the pages leaves one that somebody edited or deleted, or one in the form of an
    older release."""
    folder = stopped.root / FOLDER / "_history"
    first, second = sorted(folder.iterdir())
    kept = first.read_text(encoding="utf-8"), second.read_text(encoding="utf-8")
    first.write_text("changed by hand\n", encoding="utf-8")
    second.unlink()
    render = history._render
    monkeypatch.setattr(history, "_render", lambda content, navigation: (
        "# A newer form\n" if any(event["why"] == "count 5" for event in content) else "") + render(content, navigation))
    server, visited = start(stopped, monkeypatch)
    settled(stopped, server)
    _until(lambda: (first.read_text(encoding="utf-8"), second.exists() and second.read_text(encoding="utf-8")) == kept)
    assert read(stopped.root, "_history.md").startswith("# A newer form\n") and sum(visited) >= 3


def test_a_start_queues_every_page_that_a_changed_policy_withholds(stopped, monkeypatch):
    """Defect: a policy that closed while no service ran leaves the history pages standing as current."""
    write_broken_policy(stopped.root)
    start(stopped, monkeypatch)
    assert {state for _, state in rows(stopped.root, HISTORY)} == {"pending"}


@pytest.mark.parametrize("comparison", ["finished", "running"])
def test_the_first_save_after_a_start_leaves_the_pages_that_it_does_not_change(stopped, monkeypatch, holds, comparison):
    """Defect: the first save in each collection after a start queues all of its history pages, so each takes the
    store for its render although it did not change, and the saves beside it wait."""
    going = threading.Event()
    windows = CollectionWriter.stale_history_pages
    monkeypatch.setattr(CollectionWriter, "stale_history_pages", lambda writer, after, **kwargs: (
        windows(writer, after, **kwargs) if going.is_set() else ({}, after)))
    if comparison == "finished":
        going.set()
        server, _ = start(stopped, monkeypatch)
    else:
        stopped.manager = writer_lease.start_server_lifecycle()
        _until(lambda: stopped.manager.status().get("collection_store", {}).get("status") == "admitted")
        server = runtime._server(stopped.root)
    call(stopped.root, "record_memory", action="update", collection=CID, item_key=ROW, changes={"count": 6}, why="count 6",
         expected_container_hash=stopped.last["after_container_hash"],
         expected_item_version=stopped.last["after_item_hash"])
    if comparison == "running":
        # The other views of the save publish meanwhile.
        _until(lambda: rows(stopped.root, "SELECT DISTINCT kind FROM projection_state WHERE state='pending'") == [("history",)])
        going.set()
    _until(lambda: "count 6" in read(stopped.root, "_history.md"))
    settled(stopped, server)
    rendered = [page for hold in holds for page in hold.pages]
    assert any("count 6" in page for page in rendered) and not any("first count" in page for page in rendered)


def test_a_save_after_the_comparison_renders_the_changed_pages_alone(reopened, holds):
    """Defect: the sweep of the first save reaches every page again, one hold for each page, also where a start
    compared more collections than the writer keeps history windows."""
    compare(reopened)
    holds.clear()
    _correct(reopened, EVENTS)
    publish(reopened, limit=1)
    assert sum(len(hold.pages) for hold in holds) <= 6
    assert "correct count to 42" in reopened.root.joinpath(FOLDER, "_history.md").read_text(encoding="utf-8")


def test_the_repair_of_one_page_renders_no_other_numbered_page(reopened, holds):
    """Defect: before the first save, the repair of one page that somebody edited compares every page of the history
    in the same hold, each with its own walk over the history."""
    page = numbered(reopened, 1)
    kept = page.read_text(encoding="utf-8")
    page.write_text("changed by hand\n", encoding="utf-8")
    holds.clear()
    reopened.reconcile_views(paths={page.relative_to(reopened.root).as_posix(): None})
    assert page.read_text(encoding="utf-8") == kept
    assert max(len(hold.pages) for hold in holds) <= 2 and max(hold.events for hold in holds) <= 4 * EVENTS


def test_the_drain_before_a_stop_shares_one_walk_over_the_history_in_each_hold(reopened, holds):
    """Defect: the drain walks the history once for each page that its sweep reaches, all in one hold."""
    _correct(reopened, EVENTS)
    holds.clear()
    views.drain_pending(reopened, limit=16)
    assert max(hold.events for hold in holds) <= 6 * EVENTS


@pytest.mark.parametrize("damage", ["deleted", "edited", "never queued"])
def test_the_first_save_repairs_a_page_that_no_comparison_found_current(reopened, damage):
    """Defect: a store that opens with a history page that is gone or changed, or that a stopped process never
    queued, keeps it so after the next save, because the sweep trusts what the store recorded of the page."""
    page = numbered(reopened, 1)
    kept = page.read_text(encoding="utf-8")
    page.unlink()
    if damage == "edited":
        page.write_text("changed by hand\n", encoding="utf-8")
    if damage == "never queued":
        reopened.connection.execute("DELETE FROM projection_state WHERE path=?", (page.relative_to(reopened.root).as_posix(),))
        compare(reopened)  # it sees the published pages alone
    _correct(reopened, EVENTS)
    publish(reopened, limit=1)
    assert page.read_text(encoding="utf-8") == kept
