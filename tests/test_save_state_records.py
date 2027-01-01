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
    read_engine_client,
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


def asked(route: save_route.Route, command: str) -> dict[str, Any]:
    """The state that the core would get with a save."""
    manager = SimpleNamespace(
        idempotency=SimpleNamespace(ask_core=lambda *_: True),
        _mutation_coordinator_for=lambda _root: SimpleNamespace(current_thread_holds_boundary=lambda: False))
    with request_scope(OWNER):
        _route, frame, _stands = save_route._request(
            manager, route.root, command, "token", {}, key="key", public_key=None)
    return frame["state"]


@pytest.fixture
def reads(monkeypatch) -> Counter[str]:
    """How often this thread walks the vault, lists it, proves who owns which path, and opens the store."""
    counts, here = Counter[str](), threading.get_ident()

    def count(where: Any, name: str) -> None:
        plain = getattr(where, name)

        def counted(*args: Any, **options: Any) -> Any:
            asks = sys._getframe(1).f_code.co_name
            # The head that the lease is checked against has a reader of its own kind.
            if threading.get_ident() == here and asks != "_open_head":
                # A pool opens one more while the store thread has its others.
                counts["lent" if asks == "_take" else name] += 1
            return plain(*args, **options)

        monkeypatch.setattr(where, name, counted)

    count(vault_module, "walk_vault_md")
    count(semantic_contract, "_disk_page_census")
    count(artifact_census, "vault_listing")
    count(ownership, "resolve")
    count(connection, "_open_read_only")
    return counts


@pytest.mark.parametrize("command", ["add_record", "add_plan_item"])
def test_a_row_looks_at_the_files_of_the_vault_once(route, reads, command):
    """Catches a save that walks the vault again for the titles that the save before it read, or that lists the vault for
    each part of its state. Both grow with the vault."""
    first = asked(route, command)
    reads.clear()

    assert asked(route, command) == first
    assert (reads["walk_vault_md"], reads["_disk_page_census"]) == (0, 1)
    assert reads["vault_listing"] == 1


@pytest.mark.parametrize("command", ["add_record", "add_plan_item"])
def test_a_row_reads_the_store_through_the_readers_that_the_service_keeps(route, reads, command):
    """Catches a part of the state that opens the store for itself, which reads the whole schema again."""
    asked(route, command)
    reads.clear()
    asked(route, command)
    assert reads["_open_read_only"] == 1, "only the look at the vault's mode has a reader of its own"


def test_a_process_that_serves_no_store_opens_few_readers_for_a_row(route, reads, monkeypatch):
    """Catches one reader for each part, where no service keeps any."""
    monkeypatch.setattr(runtime, "_SERVING", {})
    with request_scope(OWNER):
        save_state_records.state(route.root, plans=True)
    # The view and the proofs of who owns which path beside it, and the look at the vault's mode.
    assert (reads["lent"], reads["_open_read_only"]) == (2, 1)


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
