"""The door's proof of a search, over a store that the product made and the replies that the product gives.

A reply is Python's own, which the engine's equals (``native/test_search_parity.py``). Its revision and its records are
the ones that the engine keeps for it: `store.rs` for the revision, `search/mod.rs` for a hit and a page beside it,
`search/links.rs` for a link that a hit shows, and `citations.rs` for a row that cites a hit.
"""

from __future__ import annotations

import asyncio
import dataclasses
import sqlite3
from contextlib import closing

import pytest
from _public_call import public_call
from fastmcp import Client
from test_browse_listing_pages import _deny_unrelated_folder_to_owner
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixture's dependency
)
from test_read_door_recall import packet, recall  # noqa: F401 - the fixture is used by name
from test_read_door_serve import ask  # noqa: F401 - the fixture is used by name
from test_vault_store_migration import (  # noqa: F401
    ALPHA,
    BETA,
    build_indexes,
    migrate_apply,
    vault,
)

from evermatter import (
    extraction_parts,
    find,
    page_names,
    read_door,
    read_door_release,
    read_door_search,
    read_door_serve,
    read_engine_client,
    semantic_contract,
    server,
    structured_collections,
    writer_lease,
)
from evermatter.collection_store import connection
from evermatter.governance.principal import local_owner_principal, request_scope

LAMPS = "Knowledge Base/Notes/Lamps.md"
GAUGE = "Knowledge Base/Notes/Gauge.md"
GAUGE_ID = "12345678-1234-4abc-8def-123456789abc"
REEF = "Knowledge Base/Notes/Unrelated/Reef.md"
REEF_ID = "12345678-1234-4abc-8def-123456789abd"
TWINS = ("Knowledge Base/Notes/North/Buoy.md", "Knowledge Base/Notes/South/Buoy.md")
WORK = "Knowledge Base/Records/Work/_collection.md"

PAGES = {
    LAMPS: "---\ntitle: Harbor lamps\ntype: note\n---\n# Harbor lamps\n\nThe lamps burn oil, as [[Beta]] says, near "
           "[[Knowledge Base/Notes/Alpha]] and [[No such lamp]], per [the list](LIST.md).\n",
    GAUGE: f"---\ntitle: Tide gauge\ntype: note\nexomem_id: {GAUGE_ID}\n---\n# Tide gauge\n\nThe float sticks, see [[Buoy]] "
           "and [[Lost/Jetty]].\n",
    REEF: f"---\ntitle: Reef\ntype: note\nexomem_id: {REEF_ID}\n---\n# Reef\n\nIt lies dry at noon.\n",
    **{path: "---\ntitle: Buoy\ntype: note\n---\n# Buoy\n\nPainted red.\n" for path in TWINS},
}


READ = read_door_release.read  # The fixture of the served flow puts a stand-in in its place.


@pytest.fixture
def store(vault, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "load_dotenv", lambda *_args, **_kwargs: None)
    for path, text in PAGES.items():
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_text(text, encoding="utf-8")
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    return vault


def rows(root, statement: str, *values) -> list[tuple]:
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as reader:
        return reader.execute(statement, values).fetchall()


def changed(root, statement: str, *values) -> None:
    """Change the store as a commit between two reads does."""
    with closing(sqlite3.connect(connection.store_path(root))) as writer, writer:
        assert writer.execute(statement, values).rowcount == 1


def python_reply(root, query: str, **more) -> dict:
    """The reply of the service, which holds the names of the pages. The door's own process holds none."""

    async def asked():
        async with Client(server.build_server(require_auth=False)) as client:
            reply = await client.call_tool(*public_call("search_memory", {"query": query, **more}), raise_on_error=False)
            return reply.structured_content.get("result", reply.structured_content)

    semantic_contract.build_corpus_context(root)
    assert find.await_query_resolver_build(root, 60) is not None
    try:
        return asyncio.run(asked())
    finally:
        find.clear_cache()
        writer_lease.reset_managers_for_tests()


def record(root, path: str, unit: str | None = None, **more) -> dict:
    """What the engine keeps of a page. A hit without an identity and a page beside a hit bear their path."""
    [[revision]] = rows(root, "SELECT revision FROM store_pages WHERE path = ?", path)
    return {"path": path, "unit": unit or path, "revision": revision, "fragment": "", "whole": False, **more}


def cited(root) -> tuple[dict, list[dict]]:
    """A row that cites a page: what the hit says of it, and what the engine keeps of the row and its collection."""
    [[collection, generation, key, version]] = rows(
        root, "SELECT c.collection_id, c.generation, i.item_key, i.row_version FROM collections c"
              " JOIN items i USING (collection_id) WHERE c.manifest_path = ?", WORK)
    assert generation != version, "control: the two numbers differ"
    shown = {"ref": structured_collections.record_ref(collection, key), "label": "One", "collection_title": "Work",
             "field": "related"}
    of_one = {"path": WORK, "fragment": "", "whole": False}
    return shown, [{**of_one, "unit": key, "revision": version}, {**of_one, "unit": collection, "revision": generation}]


def checked(root, reply: dict, records: list[dict], logged: list[str], *, before=None, revision: int | None = None):
    """The faults that the door finds in a reply of the engine, over the view that it opens for each request."""
    if revision is None:
        [[revision]] = rows(root, "SELECT CAST(value AS INTEGER) FROM store_meta WHERE key = 'commit_seq'")
    answer = read_engine_client.EngineReply("served", None, reply, records=records, revision=revision)
    with request_scope(local_owner_principal(surface="mcp")):
        before = before or read_door_search.commits(root)
        with read_door_serve._page_view(root):  # noqa: SLF001 - the view of the door's release step
            proof = read_door_release.read(root, answer, before=before)
            return proof.check(root, reply, logged, search=True), proof


def lamps(root, **more) -> tuple[dict, list[dict], list[str]]:
    """A search with three hits. The first links the other two and a page that nobody wrote."""
    reply = python_reply(root, "lamps burn oil", **more)
    logged = [LAMPS, BETA, ALPHA]
    assert [hit["title"] for hit in reply["hits"]] == ["Harbor lamps", "Beta", "Alpha"], reply
    assert "[[No such lamp]]" in reply["hits"][0]["excerpt"], reply
    return reply, [record(root, path) for path in (*logged, BETA, ALPHA)], logged


@pytest.mark.parametrize("more", [{}, {"detail": "full"}], ids=["by id", "every detail"])
def test_a_real_search_has_its_proof(store, more):
    """Catches a proof that no reply of the engine can pass, so that the judge compares none. The store counts the commits
    of pages and of collections apart, and the engine tells the second number."""
    [[pages, collections]] = rows(
        store, "SELECT revision, (SELECT CAST(value AS INTEGER) FROM store_meta WHERE key = 'commit_seq') FROM store_mode")
    assert pages != collections, "control: the two numbers differ"
    faults, proof = checked(store, *lamps(store, **more))
    assert faults == () and proof.paths == {LAMPS, BETA, ALPHA}


@pytest.mark.parametrize(("spoiled", "fault"), [
    (lambda records: records[:1] + records[2:3], "$.reply.hits[]:unrecorded"),
    (lambda records: [{**records[0], "revision": 0}, *records[1:]], "$.records[].revision:value"),
    (lambda records: [{**records[0], "unit": BETA}, *records[1:]], "$.records[].unit:unrecorded"),
], ids=["a hit without a record", "another version of the page", "the unit of another page"])
def test_a_real_search_without_its_whole_proof_has_a_fault(store, spoiled, fault):
    reply, records, logged = lamps(store)
    assert fault in checked(store, reply, spoiled(records), logged)[0]


def test_a_row_that_cites_a_hit_has_its_proof(store):
    """Catches a row's record that is held against the numbers of its collection."""
    reply = python_reply(store, "float sticks", limit=1)
    [hit] = reply["hits"]
    assert hit["ref"].endswith(GAUGE_ID), reply
    shown, records = cited(store)
    hit |= {"cited_by_count": 1, "cited_by": [shown]}
    page = record(store, GAUGE, hit["ref"])
    faults, proof = checked(store, reply, [page, *records], [GAUGE])
    assert faults == () and {GAUGE, WORK} <= proof.paths
    row, collection = records
    assert "$.records[].revision:value" in checked(
        store, reply, [page, {**row, "revision": row["revision"] + 1}, collection], [GAUGE])[0]
    assert "$.records[].unit:unrecorded" in checked(
        store, reply, [page, {**collection, "unit": "no-such-row"}, collection], [GAUGE])[0]
    assert "$.reply.hits[].cited_by[].ref:unrecorded" in checked(store, reply, [page, row], [GAUGE])[0], (
        "a row says nothing of its collection's release")


def test_a_hit_is_named_by_the_version_that_its_file_holds(store):
    """Catches a hit that never leaves while its file waits for a save or was edited since: Python names it by the file."""
    reply, records, logged = lamps(store)
    saved = reply["hits"][0]["id"]
    (store / LAMPS).write_text(PAGES[LAMPS] + "\nThe wick is new.\n", encoding="utf-8")
    held, other = (page_names.read_identity(store, path).id for path in (LAMPS, BETA))
    assert held != saved, "control: the file holds another version"
    reply["hits"][0]["id"] = held
    assert checked(store, reply, records, logged)[0] == ()
    reply["hits"][0]["id"] = other
    assert "$.reply.hits[]:unrecorded" in checked(store, reply, records, logged)[0]


def test_a_part_of_a_long_extraction_can_leave_with_its_page(store):
    """Catches a part that the proof accepts and the release step then keeps back: the store has no row of it."""
    reply, records, logged = lamps(store)
    part = extraction_parts.part_path(store / LAMPS, 2)
    part.parent.mkdir()
    part.write_text("The lamps burn oil until dawn.\n", encoding="utf-8")
    path = part.relative_to(store).as_posix()
    of_part = {"path": path, "unit": path, "revision": 0, "fragment": "", "whole": False}
    faults, proof = checked(store, reply, [*records, of_part], logged)
    assert faults == () and path in proof.paths
    with request_scope(local_owner_principal(surface="mcp")), read_door_serve._page_view(store):  # noqa: SLF001
        assert read_door_serve._withheld(read_door.Attempt(), store, sorted(proof.paths), whole=False) == []  # noqa: SLF001


def test_a_link_that_names_no_single_page_needs_no_record(store):
    """Catches a hit that is kept back because of a link that shows no page. The door still decides on each page that
    such a link can name."""
    reply = python_reply(store, "float sticks", limit=1)
    assert "[[Buoy]]" in reply["hits"][0]["excerpt"] and "[[Lost/Jetty]]" in reply["hits"][0]["excerpt"], reply
    faults, proof = checked(store, reply, [record(store, GAUGE, reply["hits"][0]["ref"])], [GAUGE])
    assert faults == ()
    assert (proof.paths, proof.beside) == ({GAUGE}, set(TWINS))


def test_a_unit_leaves_only_by_the_record_of_itself_and_of_its_page(store):
    """Catches a search for units that never leaves, and a unit that leaves by the record of another unit or page."""
    anchor = "unit-" + "a" * 64
    reference = f"evermatter://memory/{GAUGE_ID}#{anchor}"
    reply = {"hits": [{"result_type": "semantic_unit", "unit_ref": reference, "parent_path": GAUGE, "excerpt": "It sticks."}]}
    of_unit = record(store, GAUGE, reference)
    assert checked(store, reply, [of_unit], [GAUGE])[0] == ()
    for reason, records, logged in (
        ("no record", [], [GAUGE]),
        ("the page alone", [record(store, GAUGE)], [GAUGE]),
        ("another unit", [record(store, GAUGE, f"evermatter://memory/{GAUGE_ID}#unit-{'b' * 64}")], [GAUGE]),
        ("another page", [record(store, REEF, f"evermatter://memory/{REEF_ID}#{anchor}")], [REEF]),
        ("an older version", [{**of_unit, "revision": of_unit["revision"] - 1}], [GAUGE]),
        ("another page in the log", [of_unit, record(store, REEF)], [REEF]),
    ):
        assert checked(store, reply, records, logged)[0], reason


def test_a_page_that_an_excerpt_only_tells_of_needs_no_record(store):
    """Catches a right search that counts as a leak: the engine keeps a record of a page that a hit shows and of the
    ``[[links]]`` in it, and not of a reference or a path in its words."""
    reply, records, logged = lamps(store)
    reply["hits"], logged = reply["hits"][:1], logged[:1]
    reply["hits"][0].pop("graph", None)
    faults, proof = checked(store, reply, records[:1], logged)
    assert faults == () and proof.beside == {ALPHA, BETA}
    for text in (f"The float is at evermatter://memory/{GAUGE_ID}.", f"Read [the gauge]({GAUGE}) first."):
        reply["hits"][0]["excerpt"] = text
        faults, proof = checked(store, reply, records[:1], logged)
        assert faults == () and proof.beside == {GAUGE}, text


def _said(text):
    return {"turn_slice": {"state": "ready", "items": [{"ref": LAMPS, "description": text}]}}


@pytest.mark.parametrize("told", [
    {"turn_slice": {"state": "ready", "items": [{"ref": LAMPS}]},
     "records": {"entries": [{"state": "ready", "rows": [{"values": {"chart": REEF}}]}]}},
    _said("The lamps burn oil, as [[Reef]] says."), _said(f"The lamps burn oil, as evermatter://memory/{REEF_ID} says."),
    _said("The lamps burn oil, as [the chart](Unrelated/Reef.md) says."),
], ids=["a row", "an excerpt", "a reference", "a Markdown link"])
def test_a_page_that_a_reply_only_tells_of_leaves_only_where_its_own_rule_lets_it(store, recall, monkeypatch, told):  # noqa: F811
    """Catches a page that the caller may not see and that a row, an excerpt or a Markdown link names, and a right recall
    that never leaves, because the engine keeps no record of such a page."""
    def answered():
        [[revision]] = rows(store, "SELECT CAST(value AS INTEGER) FROM store_meta WHERE key = 'commit_seq'")
        monkeypatch.setattr(read_door_release, "read", lambda root, answer, **how: READ(
            root, dataclasses.replace(answer, revision=revision), **how))
        return recall(packet(**told), [record(store, LAMPS)])[0]

    assert answered() == "served"
    _deny_unrelated_folder_to_owner(store)
    assert answered() == "names_unlisted"


def test_a_link_waits_for_a_page_whose_names_are_not_read_yet(store):
    """Catches a link that counts as naming no page while the names of a new page are still to come."""
    reply, records, logged = lamps(store)
    changed(store, "INSERT INTO store_derivation_queue (path, revision, operation, queued_at) VALUES (?, 1, 'derive', '')", BETA)
    with pytest.raises(read_door_release.egress.WorkingSetResolutionUnavailable):
        checked(store, reply, records, logged)


@pytest.mark.parametrize("moved", [
    ("UPDATE store_mode SET revision = revision + 1",),
    ("UPDATE store_meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'commit_seq'",),
], ids=["a page", "a collection"])
def test_a_commit_during_the_request_explains_a_fault_and_nothing_else_does(store, moved):
    """Catches a fault that a save between the two reads made, and a save that hides nothing but still costs the reply."""
    reply, records, logged = lamps(store)
    before = read_door_search.commits(store)
    [[revision]] = rows(store, "SELECT CAST(value AS INTEGER) FROM store_meta WHERE key = 'commit_seq'")
    stale = [{**records[0], "revision": records[0]["revision"] + 1}, *records[1:]]
    assert "$.records[].revision:value" in checked(store, reply, stale, logged, before=before, revision=revision)[0]
    changed(store, *moved)
    assert checked(store, reply, records, logged, before=before, revision=revision)[0] == ()
    with pytest.raises(read_door_serve.Pass) as passed:
        checked(store, reply, stale, logged, before=before, revision=revision)
    assert passed.value.reason == "unrecorded_moved"
    assert checked(store, reply, records, logged, before=before, revision=revision - 1)[0] == ("$.records:revision",), (
        "an answer from before the request is no answer to it")
