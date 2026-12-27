"""A collection's folder must have a name that its files can be written under (OpenSpec refuse-unwritable-collection-paths).

A create refuses such a name and says which part and character. A collection that an earlier release made there
still reads and changes, its files are never tried, and inspect and doctor say so.
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import closing
from pathlib import Path

import pytest
from test_collection_store_s1_gate import _until, coordinator
from test_collection_store_service import (  # noqa: F401 - the service fixture
    _served_vault,
    call,
    service,
)
from test_collection_store_sqlite_only import (
    FIRST,
    ITEMS,
    PATH,
    READINGS,
    ROADMAP,
    ROADMAP_PATH,
    ROADMAP_TEXT,
    SQLITE,
)
from test_collection_store_writer import (
    CID,
    create,
    manifest_path,
    manifest_text,
    store,  # noqa: F401 - the store fixture
)
from test_collection_store_writer import OTHER as HIDDEN
from test_governance_egress import _external, write_rule, write_scope

from evermatter import doctor, graph_sync
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, runtime, views
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import connector_boundary
from evermatter.governance.principal import request_scope

DECOMPOSED = "Cafe\u0301"
# Each folder name that the write path cannot write, with the character that the refusal must name.
REFUSED = [("Read: ings", ":"), ("Readings.", "."), ("Readings ", " "), ("Readings\u00a0", "\u00a0"),
           ("Read? a|b: c", ":")]
IDS = ["colon", "dot", "space", "no-break-space", "colon-after-writable-marks"]
# Names that only another platform refuses.
ELSEWHERE = ["What did I eat?", 'A "b"', "Aux", "com1.log", "Read|ings", "Read\tings", DECOMPOSED]
KEPT = ["Readings", "Read\uff1aings", "Caf\u00e9", "Anna's = #1 & more", *ELSEWHERE]


def refusal(work):
    with pytest.raises(OpError) as error:
        work()
    assert error.value.code == "INVALID_COLLECTION_PATH", error.value
    return error.value


def requires(error, field, part, character):
    """The message names the path, its part and the character; plan_memory keeps no other detail of an error."""
    assert error.message.startswith(field) and repr(part) in error.message
    assert repr(character) in error.message
    if "field" in error.details:
        assert (error.details["part"], error.details["character"]) == (part, character)


@pytest.mark.parametrize("action", ["validate", "create"])
def test_a_served_create_refuses_a_folder_name_that_no_file_can_be_written_under(
        service, action):  # noqa: F811 - the imported fixture, by name
    """Defect: the create commits, and then no file of the collection is ever written."""
    root = service.root
    why = {"why": "x"} if action == "create" else {}
    for name, character in REFUSED:
        for tool, path, text in (("record_memory", PATH.replace("Readings", name), SQLITE),
                                 ("plan_memory", ROADMAP_PATH.replace("Roadmap", name), ROADMAP_TEXT)):
            error = refusal(lambda tool=tool, path=path, text=text: call(
                root, tool, action=action, manifest_path=path, manifest_text=text, **why))
            requires(error, "manifest_path", name, character)
            assert not (root / path).parent.exists()
        source = SQLITE.replace("source: Summary", f"source: {_quoted(name)}")
        requires(refusal(lambda source=source: call(root, "record_memory", action=action, manifest_path=PATH,
                                                    manifest_text=source, **why)), "storage.source", name, character)
        assert not (root / PATH).parent.exists()


def _quoted(name):
    return json.dumps(name, ensure_ascii=False)


@pytest.mark.parametrize("name,character", REFUSED, ids=IDS)
def test_a_create_in_a_vault_without_a_store_refuses_the_same_names(tmp_path, monkeypatch, name, character):
    """Defect: a file collection takes a name that the vault cannot carry to another platform or into a store."""
    root = _served_vault(tmp_path, monkeypatch)
    path = PATH.replace("Readings", name)
    planning = manifest_path("planning").replace("Work", name)
    with coordinator(tmp_path / "coordinator.sqlite"):
        for action, why in (("validate", {}), ("create", {"why": "x"})):
            requires(refusal(lambda why=why, action=action: call(
                root, "record_memory", action=action, manifest_path=path, manifest_text=ITEMS, **why)),
                "manifest_path", name, character)
            requires(refusal(lambda why=why, action=action: call(
                root, "plan_memory", action=action, manifest_path=planning,
                manifest_text=manifest_text("planning").replace(CID, ROADMAP), **why)),
                "manifest_path", name, character)
            requires(refusal(lambda why=why, action=action: call(
                root, "record_memory", action=action, manifest_path=PATH,
                manifest_text=ITEMS.replace("source: Items", f"source: {_quoted(name)}"), **why)),
                "storage.source", name, character)
    assert not (root / path).parent.exists() and not (root / PATH).parent.exists()


@pytest.mark.parametrize("name", KEPT)
def test_a_name_that_files_can_be_written_under_is_still_created_and_published(
        service, monkeypatch, name):  # noqa: F811 - the imported fixture, by name
    """Defect: a create refuses a name that works on this machine because another platform refuses it."""
    root = service.root
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    path = PATH.replace("Readings", name)
    call(root, "record_memory", action="validate", manifest_path=path, manifest_text=SQLITE)
    call(root, "record_memory", action="create", manifest_path=path, manifest_text=SQLITE, why="x")
    _until(lambda: (root / path).is_file(), 30)


@pytest.mark.parametrize("name", ELSEWHERE)
def test_a_vault_without_a_store_still_creates_a_name_that_only_another_platform_refuses(tmp_path, monkeypatch, name):
    root = _served_vault(tmp_path, monkeypatch)
    path = PATH.replace("Readings", name)
    source = ITEMS.replace("source: Items", f"source: {_quoted(name)}")
    with coordinator(tmp_path / "coordinator.sqlite"):
        for action, why in (("validate", {}), ("create", {"why": "x"})):
            call(root, "record_memory", action=action, manifest_path=path, manifest_text=source, **why)
    assert (root / path).is_file()


def test_a_backslash_is_refused_by_validate_and_create_alike(service):  # noqa: F811 - the imported fixture, by name
    """Defect: validate passes the name, and the create then fails inside the store's own marker check."""
    path = PATH.replace("Readings", "a\\b")
    for action, why in (("validate", {}), ("create", {"why": "x"})):
        requires(refusal(lambda why=why, action=action: call(
            service.root, "record_memory", action=action, manifest_path=path, manifest_text=SQLITE, **why)),
            "manifest_path", "a\\b", "\\")


def _made_by_an_earlier_release(root, tool, path, text):
    with pytest.MonkeyPatch.context() as earlier:
        earlier.setattr(collections, "require_writable_paths", lambda manifest: None, raising=False)
        return call(root, tool, action="create", manifest_path=path, manifest_text=text, why="earlier release")


def _pending(root):
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return {path for (path,) in reader.execute("SELECT path FROM projection_state WHERE state='pending'")}


def _diagnostics(root, tool, cid):
    return {found["code"]: found["reason"]
            for found in call(root, tool, action="inspect", collection=cid)["diagnostics"]}


@pytest.mark.parametrize("name,character", [("Read: ings", ":"), ("Readings.", "."), ("R" * 200 + "\u00a0", "\u00a0")],
                         ids=["colon", "dot", "long-no-break-space"])
def test_the_service_never_tries_files_it_can_never_write_and_says_so(
        service, monkeypatch, caplog, name, character):  # noqa: F811 - the imported fixture, by name
    """Defect: one such collection fails every publication pass, so the files of every other collection wait too,
    and the service tries again for as long as it runs."""
    root = service.root
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    monkeypatch.setattr(runtime, "IMPORT_IDLE_SECONDS", 0.05)
    monkeypatch.setattr(runtime, "IMPORT_RETRY_SECONDS", 0.1)
    passes = []
    reconcile = CollectionWriter.reconcile_views
    monkeypatch.setattr(CollectionWriter, "reconcile_views",
                        lambda self, **kwargs: passes.append(time.monotonic()) or reconcile(self, **kwargs))
    path = PATH.replace("Readings", name)
    folder = path.removesuffix("_collection.md")
    with caplog.at_level(logging.WARNING, logger="evermatter"):
        _made_by_an_earlier_release(root, "record_memory", path, SQLITE)
        _made_by_an_earlier_release(root, "plan_memory", ROADMAP_PATH.replace("Roadmap", name), ROADMAP_TEXT)

        # The collection itself works, and every other collection's files are written.
        first = call(root, "record_memory", action="append", collection=READINGS, item={"title": "Morning", "count": 1},
                     item_key=FIRST, why="first")
        assert first["outcome"] == "committed"
        assert call(root, "record_memory", action="update", collection=READINGS, item_key=FIRST, changes={"count": 5},
                    why="second", expected_container_hash=first["after_container_hash"],
                    expected_item_version=first["after_item_hash"])["outcome"] == "committed"
        assert [row["count"] for row in call(root, "record_memory", action="query", collection=READINGS)["rows"]] == [5]
        call(root, "record_memory", action="append", collection=CID, item={"title": "Another"}, why="other collection")
        other = manifest_path().removesuffix("_collection.md")
        _until(lambda: _pending(root) and not any(found.startswith(other) for found in _pending(root)), 30)
        _until(lambda: any("cannot be written" in record.getMessage() for record in caplog.records), 30)

        # Many retry intervals later nothing has been tried again.
        settled = len(passes)
        time.sleep(1.5)
        assert len(passes) == settled
    assert {found for found in _pending(root) if found.startswith(folder)}
    said = [record.getMessage() for record in caplog.records if "cannot be written" in record.getMessage()]
    assert len(said) == len(set(said)) == 2  # once for each of the two collections
    assert not [record for record in caplog.records if "retrying later" in record.getMessage()]

    for tool, cid in (("record_memory", READINGS), ("plan_memory", ROADMAP)):
        found = _diagnostics(root, tool, cid)
        assert repr(character) in found[views.VIEW_PATH_REFUSED] and "not try" in found[views.VIEW_PATH_REFUSED]
        assert "PROJECTION_PENDING" not in found
    assert views.VIEW_PATH_REFUSED not in _diagnostics(root, "record_memory", CID)

    check = doctor._check_collection_view_paths(root)
    assert check.status == "warn" and path in check.message and repr(character) in check.message
    assert set(check.details["collections"]) == {path, ROADMAP_PATH.replace("Roadmap", name)}


def test_a_new_write_is_still_published_beside_a_collection_whose_files_can_never_be_written(
        service, monkeypatch):  # noqa: F811 - the imported fixture, by name
    """Defect: leaving out one collection's files stops the pass that later writes elsewhere need."""
    root = service.root
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    _made_by_an_earlier_release(root, "record_memory", PATH.replace("Readings", "Read: ings"), SQLITE)
    _until(lambda: only_stuck(root), 30)
    call(root, "record_memory", action="create", manifest_path=PATH, why="a good name",
         manifest_text=SQLITE.replace(READINGS, ROADMAP))
    _until(lambda: (root / PATH).is_file(), 10)
    _until(lambda: only_stuck(root), 10)
    assert not {found for found in _pending(root) if found.startswith(PATH.removesuffix("_collection.md"))}


def only_stuck(root):
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        publishable, stuck = views.pending_views(reader)
        return bool(stuck) and not publishable


def test_stuck_files_cost_a_write_no_pass_and_an_idle_service_no_read(
        service, monkeypatch):  # noqa: F811 - the imported fixture, by name
    """Defect: each write in the vault opens a transaction for every stuck row, twice, and each idle second
    reads all of them again."""
    root = service.root
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    monkeypatch.setattr(runtime, "IMPORT_IDLE_SECONDS", 0.05)
    _made_by_an_earlier_release(root, "record_memory", PATH.replace("Readings", "Read: ings"), SQLITE)
    _until(lambda: only_stuck(root), 30)
    stuck, visited, looks = _pending(root), [], []
    reconcile, look, eligible = CollectionWriter.reconcile_views, views.pending_views, views.PublicationBatch.eligible
    passes = []
    monkeypatch.setattr(CollectionWriter, "reconcile_views",
                        lambda self, **kwargs: passes.append(1) or reconcile(self, **kwargs))
    monkeypatch.setattr(views, "pending_views", lambda conn: looks.append(1) or look(conn))
    monkeypatch.setattr(views.PublicationBatch, "eligible",
                        lambda self, projection: visited.append(projection["path"]) or eligible(self, projection))

    call(root, "record_memory", action="append", collection=CID, item={"title": "Another"}, why="other collection")
    _until(lambda: looks and only_stuck(root), 30)
    time.sleep(0.3)
    assert visited and stuck.isdisjoint(visited)
    assert _pending(root) == stuck

    settled = len(passes), len(looks)
    time.sleep(1.0)  # many idle ticks
    assert (len(passes), len(looks)) == settled


def test_stuck_files_are_left_alone_while_another_file_waits_for_its_own_reason(
        service, monkeypatch, caplog):  # noqa: F811 - the imported fixture, by name
    """Defect: while any other file waits, the stuck ones are tried again without end and the log stays silent,
    although inspect and doctor say that the service does not try them."""
    root = service.root
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    monkeypatch.setattr(runtime, "IMPORT_IDLE_SECONDS", 0.05)
    monkeypatch.setattr(runtime, "IMPORT_RETRY_SECONDS", 0.1)
    blocked, refused, visited = [True], CollectionWriter._publication_refused, []
    monkeypatch.setattr(CollectionWriter, "_publication_refused",
                        lambda self, cid: cid == CID and blocked[0] or refused(self, cid))
    eligible = views.PublicationBatch.eligible
    path = PATH.replace("Readings", "Read: ings")
    with caplog.at_level(logging.WARNING, logger="evermatter"):
        _made_by_an_earlier_release(root, "record_memory", path, SQLITE)
        call(root, "record_memory", action="append", collection=CID, item={"title": "Another"}, why="other collection")
        other = {found for found in _pending(root) if found.startswith(manifest_path().removesuffix("_collection.md"))}
        assert other
        monkeypatch.setattr(views.PublicationBatch, "eligible",
                            lambda self, projection: visited.append(projection["path"]) or eligible(self, projection))
        _until(lambda: len(visited) > 5 * len(other), 30)  # the other file is retried, as it should be
        said = [record.getMessage() for record in caplog.records if "cannot be written" in record.getMessage()]
    assert set(visited) <= other
    assert len(said) == 1 and READINGS in said[0]
    assert "not try" in _diagnostics(root, "record_memory", READINGS)[views.VIEW_PATH_REFUSED]
    assert "PROJECTION_PENDING" in _diagnostics(root, "record_memory", CID)
    blocked[0] = False
    _until(lambda: only_stuck(root), 30)


@pytest.mark.parametrize("boundary", [True, False], ids=["connector-boundary", "policy-only"])
def test_inspect_tells_a_restricted_caller_nothing_about_a_stuck_file_of_a_withheld_row(
        store, monkeypatch, boundary):  # noqa: F811 - the imported fixture, by name
    """Defect: the fault comes from any pending row, so a caller reads the name of a folder it may not see, and
    loses the notice about the files that it may see."""
    if boundary:
        monkeypatch.setattr(connector_boundary, "unrestricted", lambda root, who, **_kwargs: False)
    create(store)
    shown = store.append_record(CID, item={"title": "Shown"}, item_key=FIRST, why="visible")["affected_paths"][0]
    store.reconcile_views()
    write_scope(store.root, paths=f"Records/**/{HIDDEN}.md")
    write_rule(store.root, ceiling=0)

    def inspected():
        with request_scope(_external()):
            found = store.inspect_collection(CID)
        if not boundary:
            # An older difference, no matter of a pending file: without a boundary these two say whether all rows show.
            del found["audit"], found["lifecycle_guards"]["expected_container_hash"]
        return json.dumps(found, sort_keys=True)

    def pend(path, moved=None):
        store.connection.execute("UPDATE projection_state SET state='pending', path=? WHERE path=?", (moved or path, path))

    folder = Path(shown).parent.as_posix()
    store.reconcile_views()
    store.reconcile_views()
    without = inspected()
    assert "PENDING" not in without and "VIEW_PATH" not in without
    hidden = store.append_record(CID, item={"title": "Hidden"}, item_key=HIDDEN, why="x")
    assert inspected() == without
    store.reconcile_views()
    secret = f"{folder}/Secret: plan/Hidden.md"
    pend(hidden["affected_paths"][0], secret)
    assert inspected() == without

    # With a file that the caller may see, the notice about that file stays.
    pend(shown)
    pending = inspected()
    assert "PROJECTION_PENDING" in pending and "Secret" not in pending and views.VIEW_PATH_REFUSED not in pending
    pend(shown, f"{folder}/Plain: view/Shown.md")
    named = inspected()
    assert "Plain: view" in named and views.VIEW_PATH_REFUSED in named and "Secret" not in named
    assert "PROJECTION_PENDING" not in named


def test_a_healthy_vault_has_no_finding(service):  # noqa: F811 - the imported fixture, by name
    assert doctor._check_collection_view_paths(service.root) is None


def test_a_revision_cannot_move_the_source_to_any_other_path(
        service):  # noqa: F811 - the imported fixture, by name
    """`storage.source` never changes in place, so no revision can bring a refused name in."""
    root = service.root
    call(root, "record_memory", action="create", manifest_path=PATH, manifest_text=SQLITE, why="x")
    guards = call(root, "record_memory", action="inspect", collection=READINGS)["lifecycle_guards"]
    with pytest.raises(OpError) as error:
        call(root, "record_memory", action="revise", collection=READINGS, why="move", **guards,
             manifest_text=SQLITE.replace("source: Summary", 'source: "Sum: mary"'))
    assert error.value.code == "IMMUTABLE_COLLECTION_REPRESENTATION"


def test_the_named_fault_and_the_canonical_rule_agree():
    """Defect: a second list of characters lets a create pass what the graph's rule refuses."""
    good = ["a", "a/b.md", "Caf\u00e9/x", " a", "a\uff1ab", "conn"]
    bad = ["", "/a", "a/", "a//b", "./a", "a/../b", "C:", "C:" + "/a", "a\\b", "a\x00", "a\x1f", "a.", "a ", "a/nul.md",
           "a|b", "a?", "a\u0301",
           *(f"a/{name}/b" for name, character in REFUSED if character != "\u00a0")]
    for path in good:
        assert graph_sync._is_canonical_relative_path(path) and graph_sync.relative_path_fault(path) is None
    for path in bad:
        assert not graph_sync._is_canonical_relative_path(path) and graph_sync.relative_path_fault(path) is not None
    assert not graph_sync._is_canonical_relative_path(None)


def test_each_platform_refuses_what_it_cannot_write(monkeypatch):
    """Defect: a collection whose files are written today, such as one named `A|b` on Linux, stops being written."""
    path = "Knowledge Base/Records/{}/_collection.md"
    monkeypatch.setattr(views.os, "name", "posix")
    for name in KEPT:
        assert views.publication_fault(path.format(name)) is None
    for name, character in REFUSED:
        fault = views.publication_fault(path.format(name))
        assert (fault.part, fault.character) == (name, character)
    # The part at fault is named, not an earlier one that only another platform refuses.
    assert views.publication_fault("Knowledge Base/A|b/ c/D: e/_collection.md").part == "D: e"
    monkeypatch.setattr(views.os, "name", "nt")
    for name, character in (("A|b", "|"), ("A?", "?"), ("Aux", None), ("A.", "."), ("A\u00a0", "\u00a0")):
        fault = views.publication_fault(path.format(name))
        assert (fault.part, fault.character) == (name, character)
    assert views.publication_fault(path.format(DECOMPOSED)) is None
    assert views.publication_fault("top.md") is None
