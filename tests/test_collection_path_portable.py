"""A collection's folder must have a name that its files can be written under (OpenSpec refuse-unwritable-collection-paths).

A create refuses such a name and says which part and character. A collection that an earlier release made there
still reads and changes, its files are given up on after two passes, and inspect and doctor say so.
"""

from __future__ import annotations

import logging
import time
from contextlib import closing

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
from test_collection_store_writer import CID, manifest_path, manifest_text

from evermatter import doctor, graph_sync
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, runtime, views
from evermatter.collection_store.writer import CollectionWriter

DECOMPOSED = "Cafe\u0301"
# Each refused folder name with the character that the refusal must name; None where the whole name is reserved.
REFUSED = [("Read: ings", ":"), ("Read|ings", "|"), ("Read?", "?"), ("Read\tings", "\t"), ("Readings.", "."),
           ("Readings ", " "), ("CON", None), ("com1.log", None), (DECOMPOSED, "e"), ("Readings\u00a0", "\u00a0")]
IDS = ["colon", "pipe", "question", "tab", "dot", "space", "device", "device-suffix", "decomposed", "no-break-space"]
KEPT = ["Readings", "Read\uff1aings", "Caf\u00e9", "Anna's = #1 & more"]


def refusal(work):
    with pytest.raises(OpError) as error:
        work()
    assert error.value.code == "INVALID_COLLECTION_PATH", error.value
    return error.value


def requires(error, field, part, character):
    """The message names the path, its part and the character; plan_memory keeps no other detail of an error."""
    assert error.message.startswith(field) and repr(part) in error.message
    if character is not None:
        assert repr(character) in error.message
    if "field" in error.details:
        assert (error.details["part"], error.details.get("character")) == (part, character)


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
    return '"' + name.replace("\t", "\\t") + '"'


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
    root = service.root
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    path = PATH.replace("Readings", name)
    call(root, "record_memory", action="create", manifest_path=path, manifest_text=SQLITE, why="x")
    _until(lambda: (root / path).is_file(), 30)


def _made_by_an_earlier_release(root, tool, path, text):
    with pytest.MonkeyPatch.context() as earlier:
        earlier.setattr(collections, "require_portable_paths", lambda manifest: None, raising=False)
        return call(root, tool, action="create", manifest_path=path, manifest_text=text, why="earlier release")


def _pending(root):
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return {path for (path,) in reader.execute("SELECT path FROM projection_state WHERE state='pending'")}


def _diagnostics(root, tool, cid):
    return {found["code"]: found["reason"]
            for found in call(root, tool, action="inspect", collection=cid)["diagnostics"]}


@pytest.mark.parametrize("name,character", [("Read: ings", ":"), ("Readings.", "."), ("R" * 200 + "\u00a0", "\u00a0")],
                         ids=["colon", "dot", "long-no-break-space"])
def test_the_service_gives_up_on_files_it_can_never_write_and_says_so(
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
        assert repr(character) in found[views.VIEW_PATH_REFUSED] and "stopped trying" in found[views.VIEW_PATH_REFUSED]
        assert "PROJECTION_PENDING" not in found
    assert views.VIEW_PATH_REFUSED not in _diagnostics(root, "record_memory", CID)

    check = doctor._check_collection_view_paths(root)
    assert check.status == "warn" and path in check.message and repr(character) in check.message
    assert set(check.details["collections"]) == {path, ROADMAP_PATH.replace("Roadmap", name)}


def test_a_new_write_is_still_published_after_the_service_gave_up_on_another_collection(
        service, monkeypatch):  # noqa: F811 - the imported fixture, by name
    """Defect: giving up on one collection's files stops the pass that later writes elsewhere need."""
    root = service.root
    monkeypatch.setattr(runtime, "PUBLISH_INTERVAL_SECONDS", 0.1)
    _made_by_an_earlier_release(root, "record_memory", PATH.replace("Readings", "Read: ings"), SQLITE)
    _until(lambda: service_gave_up(root), 30)
    call(root, "record_memory", action="create", manifest_path=PATH, why="a good name",
         manifest_text=SQLITE.replace(READINGS, ROADMAP))
    _until(lambda: (root / PATH).is_file(), 10)
    _until(lambda: service_gave_up(root), 10)
    assert not {found for found in _pending(root) if found.startswith(PATH.removesuffix("_collection.md"))}


def service_gave_up(root):
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return views.only_unpublishable(reader)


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
           *(f"a/{name}/b" for name, _character in REFUSED[:-1])]
    for path in good:
        assert graph_sync._is_canonical_relative_path(path) and graph_sync.relative_path_fault(path) is None
    for path in bad:
        assert not graph_sync._is_canonical_relative_path(path) and graph_sync.relative_path_fault(path) is not None
    assert not graph_sync._is_canonical_relative_path(None)


def test_only_a_name_that_this_platform_can_never_write_is_given_up_on(monkeypatch):
    """Defect: a collection whose files are written today, such as one named `A|b` on Linux, stops being written."""
    path = "Knowledge Base/Records/{}/_collection.md"
    monkeypatch.setattr(views.os, "name", "posix")
    for name in ("A|b", "CON", DECOMPOSED, *KEPT):
        assert views.publication_fault(path.format(name)) is None
    for name in ("A: b", "A.", "A ", "A\u00a0"):
        assert views.publication_fault(path.format(name)).part == name
    monkeypatch.setattr(views.os, "name", "nt")
    assert views.publication_fault(path.format("A|b")).character == "|"
    assert views.publication_fault(path.format(DECOMPOSED)) is None
    assert views.publication_fault("top.md") is None
