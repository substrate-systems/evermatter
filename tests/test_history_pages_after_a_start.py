"""A start of the service writes only the history pages that no longer hold their render."""

import pytest
from test_collection_store_idle_background import idle_service, rows  # noqa: F401 - the fixture is used by name
from test_collection_store_s1_gate import ROW, _until
from test_collection_store_service import call
from test_collection_store_writer import CID
from test_governance_egress import write_broken_policy

from evermatter import writer_lease
from evermatter.collection_store import history, runtime
from evermatter.collection_store.writer import CollectionWriter

FOLDER = "Knowledge Base/Records/Work"
HISTORY = "SELECT path,state FROM projection_state WHERE kind='history' ORDER BY path"


@pytest.fixture
def stopped(idle_service, monkeypatch):  # noqa: F811
    """A stopped service whose history fills the main page and two numbered pages, all written and confirmed."""
    monkeypatch.setattr(history, "MAIN_ENTRIES", 2)
    monkeypatch.setattr(history, "PAGE_ENTRIES", 2)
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


def test_the_first_save_after_a_start_queues_only_the_pages_that_it_changes(stopped, monkeypatch):
    """Defect: the first save in each collection after a start writes all of its history pages again."""
    server, _ = start(stopped, monkeypatch)
    queued, queue = [], CollectionWriter._pending_basis

    def counted(writer, path, *args, **kwargs):
        queued.append(path.rpartition("/")[2])
        return queue(writer, path, *args, **kwargs)

    monkeypatch.setattr(CollectionWriter, "_pending_basis", counted)
    call(stopped.root, "record_memory", action="update", collection=CID, item_key=ROW, changes={"count": 6}, why="count 6",
         expected_container_hash=stopped.last["after_container_hash"],
         expected_item_version=stopped.last["after_item_hash"])
    _until(lambda: "count 6" in read(stopped.root, "_history.md"))
    settled(stopped, server)
    first, *_, last = sorted(path.name for path in (stopped.root / FOLDER / "_history").iterdir())
    assert "_history.md" in queued and last in queued and first not in queued
