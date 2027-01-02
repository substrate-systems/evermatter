"""What a row's save states of the vault is read once, and what is kept of it for the next save is never stale.

The engine plans a row from this state and cannot see that a part of it is old. The state that keeps the titles of files
is compared here with one that is built from nothing, after each kind of change.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_state import Door, declare, door, remember  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_served import call, stored  # noqa: F401

from evermatter import (
    kbdir,
    listing_cache,
    read_engine_client,
    relation_review,
    save_rebuild,
    save_route,
    save_state_notes,
    save_state_records,
    semantic_contract,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.collection_store import connection, ownership, runtime
from evermatter.governance import artifact_census
from evermatter.governance.principal import (
    most_restrictive_principal,
    owner_principal,
    request_scope,
)

OWNER = owner_principal(surface="mcp")
BOATS = "Knowledge Base/Records/Boats/_collection.md"
BOATS_ID = "00000000-0000-4000-8000-000000000301"
COMMANDS = ["add_record", "add_plan_item"]
#: How a call says by itself which collection it is for. The service puts the path in place of a title.
NAMED = {
    "path": {"collection": BOATS}, "path with spaces": {"collection": f" {BOATS} "}, "id": {"collection": BOATS_ID},
    "reference": {"collection": f"evermatter://memory/{BOATS_ID}"},
    "operation": {"operation": "records.retract", "arguments": {"collection": BOATS}},
}
#: Calls that rest on the collections that are kept in files, or that nothing here can judge.
RESTING = {
    "nothing": {}, "title": {"collection": "Boats"}, "no text": {"collection": 5}, "no collection": {"collection": None},
    "new collection": {"collection": "Boats", "new_collection": {"natural_key": ["name"]}},
    "new collection at a path": {"collection": BOATS, "new_collection": {"natural_key": ["name"]}},
    "title of an operation": {"collection": BOATS, "operation": "records.retract", "arguments": {"collection": "Boats"}},
}


@pytest.fixture
def route(door, monkeypatch):  # noqa: F811
    """The route of a vault's rows, with no core behind it."""
    made = save_route.Route(door.root, Path("no.sock"))
    monkeypatch.setattr(made, "grant", lambda _manager: {})
    monkeypatch.setattr(save_route, "_route", lambda _root: made)
    monkeypatch.setattr(save_rebuild, "activation", lambda _root, _command: "opening")
    monkeypatch.setattr(save_rebuild, "admit", lambda *_: True)
    monkeypatch.setattr(writer_lease, "active_mutation_trace", lambda: ("request", "record_memory", "none"))
    monkeypatch.setattr(read_engine_client, "principal_frame", lambda *_: {})
    return made


def requested(
    route: save_route.Route, command: str, wire: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], save_route._Stands]:
    """The state that the core would get with a save, and what it asks at the commit."""
    manager = SimpleNamespace(
        idempotency=SimpleNamespace(ask_core=lambda *_: True),
        _mutation_coordinator_for=lambda _root: SimpleNamespace(current_thread_holds_boundary=lambda: False))
    with request_scope(OWNER):
        _route, frame, stands = save_route._request(
            manager, route.root, command, "token", wire or {}, key="key", public_key=None)
    return frame["state"], stands


def asked(route: save_route.Route, command: str, wire: dict[str, Any] | None = None) -> dict[str, Any]:
    """The state that the core gets once it asked for the files that a link may name."""
    state, _stands = requested(route, command, wire)
    assert state["links"]["loose"] is None, "the vault was walked for a row that may have no such link"
    with request_scope(OWNER):
        return save_route._stated_again(route, command, state, ["Boats"], wire or {})


@pytest.fixture
def reads(monkeypatch) -> Counter[str]:
    """How often this thread walks the vault, lists it, proves who owns which path, and opens the store. A listing of one
    folder counts under the name of that folder, and one of everything, for the files beside the store, as "vault"."""
    counts, here = Counter[str](), threading.get_ident()

    def count(where: Any, name: str) -> None:
        plain = getattr(where, name)

        def counted(*args: Any, **options: Any) -> Any:
            asks = sys._getframe(1).f_code.co_name
            # The head that the lease is checked against has a reader of its own kind.
            if threading.get_ident() == here and asks != "_open_head":
                # A pool opens one more while the store thread has its others.
                counts["lent" if asks == "_take" else (args[1] or "vault") if name == "vault_listing" and args[1:] else name] += 1
            return plain(*args, **options)

        monkeypatch.setattr(where, name, counted)

    count(vault_module, "walk_vault_md")
    count(semantic_contract, "_disk_page_census")
    count(artifact_census, "vault_listing")
    count(ownership, "resolve")
    count(connection, "_open_read_only")
    return counts


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("wire", NAMED.values(), ids=NAMED)
def test_a_row_that_names_its_collection_walks_no_folder_of_the_vault(route, reads, monkeypatch, command, wire):
    """Catches a save whose time grows with the number of folders in the vault, from its request to the answer that the core
    asks for while every other writer waits, though nothing in those folders has a part in it."""
    found = []
    plain = save_state_records.collections.discover_file_manifests
    monkeypatch.setattr(save_state_records.collections, "discover_file_manifests",
                        lambda *args, **options: found.append(1) or plain(*args, **options))
    monkeypatch.setattr(writer_lease, "commit_mark", lambda _root: writer_lease.CommitMark(Path("mark"), 7, 0))
    reads.clear()

    state, stands = requested(route, command, wire)
    with request_scope(OWNER):
        assert stands.files.look_again() and stands.files()

    assert {name: reads[name] for name in ("walk_vault_md", "_disk_page_census", "vault_listing", "vault")} == {
        "walk_vault_md": 0, "_disk_page_census": 0, "vault_listing": 0, "vault": 0}
    assert reads[kbdir.managed_join("_Schema")] > 0, "control: the registries are looked at"
    assert not found
    assert stands.files.looked_at is None, "a commit of somebody else sends the save round for a look that costs nothing"
    # What nobody looked for is not said to be absent.
    assert state["links"]["loose"] is None and state["records"]["file_titles"] is None
    assert "plans" not in state or state["plans"]["file_titles"] is None


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("wire", RESTING.values(), ids=RESTING)
def test_every_other_row_rests_on_the_collections_in_files(route, door, monkeypatch, command, wire):  # noqa: F811
    """Catches a row that goes to one of two collections of a title, or makes the second one, because a call of an unknown
    shape was taken for one that names its collection."""
    monkeypatch.setattr(writer_lease, "commit_mark", lambda _root: writer_lease.CommitMark(Path("mark"), 7, 0))
    state, stands = requested(route, command, wire)
    assert isinstance(state["records"]["file_titles"], list)
    assert "plans" not in state or isinstance(state["plans"]["file_titles"], list)
    assert stands.files.looked_at == 7
    with request_scope(OWNER):
        assert stands.files.look_again()
        comes(door)
        assert not stands.files.look_again()


def comes(door: Door) -> None:  # noqa: F811
    """Another program puts a collection that is kept in files into the vault."""
    folder = vault_module.kb_root(door.root) / "Records/Odd shelf"
    folder.mkdir(parents=True)
    (folder / "_collection.md").write_text("---\ntitle: Boats\n---\n", encoding="utf-8")


def test_the_short_look_finds_each_change_that_no_commit_moves_with(route, door, monkeypatch):  # noqa: F811
    """Catches a row that is stored under rules that somebody had changed before its commit, and a field that starts by
    itself after its owner said no. A collection in files that comes has no part in a row that names another one."""
    registry = vault_module.kb_root(door.root) / "_Schema/invented.yaml"
    registry.parent.mkdir(exist_ok=True)
    registry.write_text("entries: {}\n", encoding="utf-8")
    (stands := requested(route, "add_record", NAMED["path"])[1].files).look_again()
    with request_scope(OWNER):
        comes(door)
        assert stands.look_again() and stands()

        kept, stamp = registry.read_bytes(), registry.stat().st_mtime_ns
        registry.write_bytes(kept + b"# another\n")  # in place, so no folder has another stamp
        assert not stands()
        assert not stands.look_again() and not stands()
        registry.write_bytes(kept)
        os.utime(registry, ns=(stamp, stamp))
        assert stands.look_again() and stands(), "control: only the registry had changed"

        (registry.parent / "another.yaml").write_text("entries: {}\n", encoding="utf-8")
        assert not stands()
        (registry.parent / "another.yaml").unlink()
        assert stands.look_again() and stands()

        monkeypatch.setattr(save_state_records.automatic_collection, "allows_automatic", lambda _level: "another answer")
        assert not stands()


def test_no_look_at_the_registries_enters_the_reviews(route, door, monkeypatch):  # noqa: F811
    """Catches a save that takes longer with each page whose links somebody reviewed: each has a folder there."""
    reviews = kbdir.managed_join("/".join(relation_review.REVIEW_FOLDER))
    (door.root / reviews / "lifecycle" / "one-page").mkdir(parents=True)
    looked, stamp, lstat = [], listing_cache._directory_stamp, Path.lstat
    monkeypatch.setattr(listing_cache, "_directory_stamp", lambda path: looked.append(Path(path)) or stamp(path))
    monkeypatch.setattr(Path, "lstat", lambda path: looked.append(path) or lstat(path))
    with request_scope(OWNER):
        short = save_state_records.watch(door.root, {"collection": NAMED["path"]["collection"]})
        assert short.look_again() and short()
        within = [path for path in looked if path.is_relative_to(door.root / reviews)]
        whole = save_state_notes.watch(door.root)
        folders = whole._folders()
        within += [name for name in folders if name.startswith(reviews)]

    assert looked, "control: the folder of the registries is looked at"
    assert not within
    assert kbdir.managed_join("_Schema") in folders, "control: the look for a page has them too"


def test_the_files_that_a_link_may_name_are_added_to_a_state_that_stays(route, door):  # noqa: F811
    """Catches a second state that differs from the first in more than what the core asked for, and a part of it that the
    core would take for older than it is."""
    (door.root / "Burrow map.md").write_text("# Burrows in spring\n", encoding="utf-8")
    first, _stands = requested(route, "add_record", NAMED["path"])
    with request_scope(OWNER):
        again = save_state_records.with_loose(route.root, first, route.titles)
    assert again["links"].pop("loose")["Burrow map.md"] == "Burrows in spring"
    assert first["links"].pop("loose") is None
    assert again == first


@pytest.mark.parametrize("command", COMMANDS)
def test_a_row_looks_at_the_files_of_the_vault_once(route, reads, command):
    """Catches a save that walks the vault again for the titles that the save before it read, or that lists the vault for
    each part of its state. Both grow with the vault."""
    first = asked(route, command)
    reads.clear()

    assert asked(route, command) == first
    assert (reads["walk_vault_md"], reads["_disk_page_census"]) == (0, 0)
    assert (reads["vault_listing"], reads["vault"]) == (1, 1)


@pytest.mark.parametrize("command", COMMANDS)
def test_a_row_reads_the_store_through_the_readers_that_the_service_keeps(route, reads, command):
    """Catches a part of the state that opens the store for itself, which reads the whole schema again."""
    asked(route, command)
    reads.clear()
    asked(route, command)
    assert reads["_open_read_only"] == 0, "the look at the vault's mode takes a kept reader too"


def test_a_process_that_serves_no_store_opens_few_readers_for_a_row(route, reads, monkeypatch):
    """Catches one reader for each part, where no service keeps any."""
    monkeypatch.setattr(runtime, "_SERVING", {})
    with request_scope(OWNER):
        save_state_records.state(route.root, plans=True)
    # The view and the proofs of who owns which path beside it. The look at the vault's mode takes one of them.
    assert (reads["lent"], reads["_open_read_only"]) == (2, 0)


def test_a_plan_item_finds_the_collections_in_files_once(route, monkeypatch):
    """Catches a second search of the vault for the titles of plans, after the one for the titles of records."""
    found = []
    plain = save_state_records.collections.discover_file_manifests
    monkeypatch.setattr(save_state_records.collections, "discover_file_manifests",
                        lambda *args, **options: found.append(1) or plain(*args, **options))
    asked(route, "add_plan_item")
    assert len(found) == 1


def both(route: save_route.Route, who: Any = OWNER) -> tuple[dict[str, Any], dict[str, Any]]:
    """The state with what the route keeps, and the state that is built from nothing."""
    with request_scope(who):
        return (save_state_records.state(route.root, plans=True, titles=route.titles),
                save_state_records.state(route.root, plans=True))


def same(route: save_route.Route, who: Any = OWNER) -> dict[str, Any]:
    """The state, once the two agree to the byte. The store thread derives a page's rows after its save, so a commit may
    come between the two. A kept part that is stale never agrees."""
    last: list[dict[str, Any]] = []

    def agree() -> bool:
        last[:] = both(route, who)
        return json.dumps(last[0]) == json.dumps(last[1])

    _until(agree, seconds=30)
    return last[0]


def loose(route: save_route.Route) -> dict[str, str]:
    return same(route)["links"]["loose"]


def test_what_a_route_keeps_is_what_the_vault_says_now(route, door):  # noqa: F811
    """Catches a title of a file that has changed, come or gone since the last save, and a page that a commit
    added and that stays among the files without a row."""
    began = loose(route)
    file = door.root / "Drawings" / "Burrow map.md"
    file.parent.mkdir()

    file.write_text("# Burrows in spring\n", encoding="utf-8")
    assert loose(route) == {**began, "Drawings/Burrow map.md": "Burrows in spring"}

    stamp = file.stat().st_mtime_ns
    file.write_text("# Burrows in autum\n", encoding="utf-8")
    os.utime(file, ns=(stamp + 1, stamp + 1))  # as long as before
    assert loose(route)["Drawings/Burrow map.md"] == "Burrows in autum"

    file.unlink()
    assert loose(route) == began

    remember(door, "Quokka count", "[fact] Nine quokkas stand at the jetty.")
    _until(lambda: loose(route) == began, seconds=30)  # the page has no row until the store thread has derived it


def test_a_file_that_a_save_wrote_has_no_other_file_read_again(route, door, reads, monkeypatch):  # noqa: F811
    """Catches a save that reads the title of every file again because the save before it wrote its collection's page."""
    files = [door.root / f"Burrow {at}.md" for at in range(3)]
    for file in files:
        file.write_text("# Burrow\n", encoding="utf-8")
    asked(route, "add_record")
    files[1].write_text("# Burrow in spring\n", encoding="utf-8")
    read: list[str] = []
    plain = vault_module.WikilinkResolver.read_title
    monkeypatch.setattr(vault_module.WikilinkResolver, "read_title",
                        staticmethod(lambda path: read.append(Path(path).name) or plain(path)))
    reads.clear()

    state = asked(route, "add_record")

    assert state["links"]["loose"]["Burrow 1.md"] == "Burrow in spring"
    assert (read, reads["walk_vault_md"]) == (["Burrow 1.md"], 0)


def test_the_title_of_a_stored_page_is_read_again_only_for_other_bytes():
    """Catches a title of a page that a commit wrote again. Such a page has no row until the store thread has derived it."""
    read: list[str] = []

    def body(path: str) -> bytes:
        read.append(path)
        return f"# Title {len(read)}\n".encode()

    titles = save_state_notes.Titles()
    assert titles.in_store([("a.md", "1"), ("b.md", "1")], body) == {"a.md": "Title 1", "b.md": "Title 2"}
    assert titles.in_store([("a.md", "1"), ("b.md", "2")], body) == {"a.md": "Title 1", "b.md": "Title 3"}
    assert titles.in_store([("b.md", "2")], body) == {"b.md": "Title 3"}
    assert read == ["a.md", "b.md", "b.md"]


def test_a_registry_that_changed_is_in_the_next_state(route, door):  # noqa: F811
    """Catches a rule of Planning that is kept over a change of its registry."""
    before = same(route)["plans"]["governed"]["status"]
    values = call(door.root, "schema_memory", subject="planning-values", operation="inspect")
    call(door.root, "schema_memory", subject="planning-values", operation="save", expected_hash=values["content_hash"],
         proposal={"upsert": {"status.on-hold": {"attributes": {"class": "open"}}}}, why="items that wait")
    assert set(same(route)["plans"]["governed"]["status"]) - set(before) == {"on-hold"}


def test_nothing_that_depends_on_the_caller_is_kept_for_another_one(route, door):  # noqa: F811
    """Catches an answer about what the owner may read that reaches a caller who may read less, and the other way round."""
    declare(door)
    owners = same(route)
    others = same(route, most_restrictive_principal(surface="mcp"))
    assert others["records"]["link_text"] != owners["records"]["link_text"], "control: the two callers differ"
    assert same(route)["records"] == owners["records"]


def test_a_file_that_could_not_be_read_is_read_again(route, door, monkeypatch):  # noqa: F811
    """Catches a title that stays away after one failed read of a file that has not changed."""
    file = door.root / "Burrow map.md"
    file.write_text("# Burrows in spring\n", encoding="utf-8")
    with monkeypatch.context() as broken, request_scope(OWNER):
        broken.setattr(vault_module.WikilinkResolver, "read_title", staticmethod(lambda _path: None))
        state = save_state_records.state(route.root, plans=False, titles=route.titles)
        assert state["links"]["loose"]["Burrow map.md"] == ""
    assert loose(route)["Burrow map.md"] == "Burrows in spring"


def test_a_vault_with_an_alias_of_a_folder_is_walked_for_each_save(route, door):  # noqa: F811
    """Catches a tree that nobody can take the marks of, whose titles are kept nevertheless."""
    (door.root / "Drawings").mkdir()
    file = door.root / "Drawings" / "Burrow map.md"
    file.write_text("# Burrows in spring\n", encoding="utf-8")
    try:
        (vault_module.kb_root(door.root) / "Alias").symlink_to(door.root / "Drawings", target_is_directory=True)
    except OSError:
        pytest.skip("no links here")
    assert semantic_contract._disk_page_census(door.root) is None, "control: the tree has no marks"
    assert loose(route)["Drawings/Burrow map.md"] == "Burrows in spring"
    file.write_text("# Burrows in autumn\n", encoding="utf-8")
    assert loose(route)["Drawings/Burrow map.md"] == "Burrows in autumn"
