"""Read the history of a row through Python and through the built read engine at one store revision, and compare them.

Python is the oracle: a history that the engine serves is Python's reply byte for byte, and one that it does not port is
refused with its named reason. A wrong answer here would be a false past.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_row_history_parity.py``
"""

from __future__ import annotations

import itertools
import json
import sqlite3
import subprocess
import threading
import time
from contextlib import closing, contextmanager

import pytest
from _public_call import public_call
from anyio.from_thread import start_blocking_portal
from fastmcp import Client
from lifecycle_fixtures import PLANNING_ID, planning_manifest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_query_records_parity import collection, revise
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import SURFACE, call, engine_read, save, store_vault

from evermatter import (
    capabilities,
    init,
    kbdir,
    memory_refs,
    read_engine_client,
    read_engine_past_state,
    record_history,
)
from evermatter import server as server_module
from evermatter.collection_store import connection, history, typed_storage
from evermatter.governance.principal import owner_principal, request_scope

pytestmark = pytest.mark.timeout(400)

TOOLS = "00000000-0000-4000-8000-0000000000a1"
PLANTS = "00000000-0000-4000-8000-0000000000a2"
TREE = "exomem://memory/00000000-0000-4000-8000-0000000000b1"

#: One field of each type, out of alphabetical order. `since` and `at` make natural keys of a date and a moment.
SHED = f"""---
type: collection
exomem_id: {TOOLS}
title: Shed tools
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [tool]
  fields:
    tool: {{type: string, required: true}}
    weight: {{type: number}}
    bought: {{type: date}}
    sharpened: {{type: datetime}}
    teeth: {{type: integer}}
    lent: {{type: boolean}}
    grip: {{type: enum, enum: [wood, steel]}}
    parts:
      type: array
      items: {{type: string}}
    maker:
      type: object
      properties:
        town: {{type: string, required: true}}
        opened: {{type: date}}
    note: {{type: string}}
    page: {{type: link}}
    pages:
      type: array
      items: {{type: link}}
---
"""

#: A natural key of several types, in another order than the names.
BEDS = f"""---
type: collection
exomem_id: {PLANTS}
title: Garden beds
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [plant, day, moment, bed, page]
  fields:
    plant: {{type: string, required: true}}
    day: {{type: date, required: true}}
    moment: {{type: datetime, required: true}}
    bed: {{type: integer, required: true}}
    page: {{type: link, required: true}}
    height: {{type: number}}
---
"""

SAW = {
    "tool": "Saw", "weight": 1.0, "bought": "1998-05-04", "sharpened": "2026-01-02T03:04:05.120+02:00", "teeth": 2**53 + 1,
    "lent": False, "grip": "wood", "parts": ["blade", "handle"], "maker": {"town": "Leeds", "opened": "1902-02-28"},
    "note": "che\u0302ne \"quoted\"\\ and\ttabbed \u2028 \U0001fa9a", "page": TREE, "pages": [TREE, "[[Oak]]", "evermatter://memory/x"],
}


class Shelf:
    """A vault with a service beside it, and the two that answer for it."""

    def __init__(self, root, base, engine_client, portal, server, looks, binary):
        self.root, self.base, self.engine = root, base, engine_client
        self.portal, self.server, self.looks = portal, server, looks
        self.binary, self.names, self.served = binary, itertools.count(), 0

    def path(self, name):
        return f"{self.base}Records/{name}/_collection.md"

    def make(self, manifest, rows, name="Shed tools"):
        self.portal.call(collection, self.server, self.path(name), manifest, rows)

    def write(self, action, tool="record_memory", **args):
        return self.portal.call(call, self.server, tool, {"action": action, "why": f"{action} a row", **args})

    def read(self, action, tool="record_memory", **args):
        return self.portal.call(call, self.server, tool, {"action": action, **args})

    def revise(self, manifest, name="Shed tools"):
        self.portal.call(revise, self.server, self.path(name), manifest)

    def rows(self, collection=TOOLS, tool="record_memory"):
        return self.read("query", tool, collection=collection)["rows"]

    def update(self, changes, name="Saw", **args):
        self.write("update", collection=TOOLS, item_id=self.id(name), changes=changes, **args)
        return self.last()

    def id(self, name="Saw"):
        return next(row["id"] for row in self.rows() if row["tool"] == name)

    def key(self, name="Saw"):
        return next(row["record_id"] for row in self.rows() if row["tool"] == name)

    def last(self):
        """The id of the last change of the store."""
        with closing(self.store()) as store:
            return store.execute("SELECT transition_id FROM txns ORDER BY txn_id DESC LIMIT 1").fetchone()[0]

    def python(self, args, tool="record_memory"):
        reply = self.portal.call(call, self.server, tool, {"action": "history", **args})
        return {name: value for name, value in reply.items() if name not in ("store", "reporting_detail")}

    def ask(self, args, tool="record_memory", *, change=lambda past: past, saves=0, **frame):
        args = {"action": "history", **args}
        with request_scope(owner_principal(surface="mcp")), capabilities.active_surface(SURFACE):
            past = read_engine_past_state.state(
                self.root, args, profile="planning" if tool == "plan_memory" else "records", pending_saves=saves)

            def governed(sent):
                return {**sent, "governance": read_engine_client.governance_digest(self.root)}

            return engine_read(self.engine, self.root, args, "past", **{
                "state": lambda sent: {**sent, "past": change(past)}, "digests": governed, **frame})

    def same(self, args, tool="record_memory"):
        oracle, served = self.python(args, tool), self.ask(args, tool)
        assert (served.status, served.reason, served.intents) == ("served", None, []), (args, served.reason, oracle)
        assert json.dumps(served.reply) == json.dumps(oracle), args
        assert {record["path"] for record in served.records} >= {self.path_of(oracle["collection_id"])}
        self.served += 1
        return oracle

    def fails(self, args):
        """Whether Python's own answer is an error."""
        name, sent = public_call("record_memory", {"action": "history", **args})
        reply = self.portal.call(lambda: self.server.call_tool(name, sent, raise_on_error=False))
        return reply.is_error or bool((reply.structured_content or {}).get("error"))

    def refused(self, args, tool="record_memory", **frame):
        served = self.ask(args, tool, **frame)
        assert served.status != "served", args
        return served.reason

    def walk(self, args, tool="record_memory"):
        """Every page of one history, each compared, and all their revisions."""
        found, more = [], None
        while True:
            page = self.same({**args, **({"continuation": more} if more else {})}, tool)
            found += page["revisions"]
            if (more := page["continuation"]) is None:
                assert len(found) == page["retained"] == len({revision["version"] for revision in found})
                return found

    def path_of(self, collection):
        with closing(self.store()) as store:
            return store.execute("SELECT manifest_path FROM collections WHERE collection_id=?", (collection,)).fetchone()[0]

    def store(self):
        return sqlite3.connect(connection.store_path(self.root), timeout=30)

    @contextmanager
    def fresh(self):
        """Another engine that has proved nothing yet answers inside this."""
        warm, at = self.engine, self.looks.with_name(f"fresh-{next(self.names)}")
        process = subprocess.Popen(
            [self.binary, "--socket", at, "--memory-grant-bytes", "1", "--watch-stdin"], stdin=subprocess.PIPE)
        try:
            limit = time.monotonic() + 60
            while not at.exists():
                assert process.poll() is None and time.monotonic() < limit, "the engine did not start"
                time.sleep(0.01)
            self.engine = read_engine_client.ReadEngineClient(at, **PATIENT)
            self.engine.reopen_store(1)
            yield self
        finally:
            self.engine = warm
            process.stdin.close()
            process.wait(timeout=60)


@pytest.fixture(params=["nested", "root"])
def shelf(request, tmp_path, monkeypatch, coordinator_url, engine, built_engine):  # noqa: F811
    nested = request.param == "nested"
    if not nested:
        monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.ROOT)
    _, socket_path = engine
    client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        assert kbdir.bound().layout.value == request.param
        with (start_blocking_portal() as portal,
              portal.wrap_async_context_manager(Client(server_module.build_server(require_auth=False))) as server):
            shelf = Shelf(root, "Knowledge Base/" if nested else "", client, portal, server, socket_path.with_name("looks"),
                          built_engine)
            yield shelf
        assert shelf.served, "no case was compared"


def named(shelf, name="Saw"):
    return {"collection": TOOLS, "item_key": shelf.key(name)}


def test_a_row_shows_its_earlier_versions_newest_first(shelf):
    shelf.make(SHED, [SAW, {"tool": "Awl"}])
    saw = named(shelf)
    never = shelf.same(saw)
    assert never["revisions"] == [] and never["status"] == "complete" and not never["truncated"]
    shelf.update({"weight": 1})
    shelf.update({"weight": 2.5, "note": None, "parts": []})
    page = shelf.same(saw)
    newest, oldest = page["revisions"]
    assert repr(oldest["prior"]["values"]["weight"]) == "1.0" and repr(newest["prior"]["values"]["weight"]) == "1"
    # Links are shown in the current scheme, in the fields that are links alone.
    assert oldest["prior"]["values"]["page"].startswith("evermatter://")
    assert oldest["prior"]["values"]["teeth"] == 2**53 + 1
    assert "named_item_hash" not in oldest or oldest["named_item_hash"]
    # The collection by its other names, and the row by its other names.
    for collection_name in (TOOLS, shelf.path("Shed tools"), "Shed tools", "shed TOOLS", memory_refs.REF_PREFIX + TOOLS):
        assert shelf.same({**saw, "collection": collection_name}) == page
    assert shelf.same({"collection": TOOLS, "natural_key": {"tool": "Saw"}}) == page
    assert shelf.same({"collection": TOOLS, "item_id": shelf.id()}) == page
    with shelf.fresh():
        assert shelf.same(saw) == page
    assert shelf.same(named(shelf, "Awl"))["retained"] == 0


def test_a_long_history_is_walked_to_its_end(shelf):
    """A page that repeats or drops a revision at its edge, or that ends the walk too soon, is a false past."""
    shelf.make(SHED, [{"tool": "Saw", "teeth": 0}])
    for teeth in range(1, 53):
        shelf.update({"teeth": teeth})
    saw = named(shelf)
    found = shelf.walk({**saw, "limit": 50})
    assert [revision["prior"]["values"]["teeth"] for revision in found] == list(range(51, -1, -1))
    seconds = [revision["at"] for revision in found]
    assert len(set(seconds)) < len(seconds), "control: two changes share a second"
    assert shelf.walk({**saw, "limit": 1}) == found == shelf.walk(saw)
    # A position that is not in the list is the end of the list.
    away = shelf.same({**saw, "continuation": "20200101T000000000001Z-00000000"})
    assert away["revisions"] == [] and away["retained"] == 52 and not away["truncated"]

    # The time ends at the first look at the clock, then at the second, until the read ends before it.
    whole, looks = shelf.python({**saw, "limit": 3}), 0
    while True:
        shelf.looks.write_text(str(looks))
        served = shelf.ask({**saw, "limit": 3})
        if served.status == "served":
            break
        assert (served.reason, served.reply) == ("deadline", None), looks
        looks += 1
    shelf.looks.unlink()
    assert json.dumps(served.reply) == json.dumps(whole) and looks > 52, "each version of the row is a look"

    # A rule that comes while the call runs decides the reply too: only the last look can see it after half of the time.
    governance = shelf.root / shelf.base / "_Governance"
    asked, seen = {**saw, "limit": 50}, []
    began = time.monotonic()
    assert shelf.ask(asked).status == "served"
    half = (time.monotonic() - began) / 2
    existed = governance.exists()
    for _ in range(12):
        answers = []
        reader = threading.Thread(target=lambda: answers.append(shelf.ask(asked)))  # noqa: B023
        reader.start()
        time.sleep(half)
        governance.mkdir(exist_ok=True)
        (governance / "Shelf rule.yaml").write_text("a rule")
        reader.join()
        (governance / "Shelf rule.yaml").unlink()
        if not existed:
            governance.rmdir()
        seen.append(answers[0].reason)
    assert "governance" in seen, seen


def test_a_change_that_leaves_the_content_is_no_revision(shelf):
    shelf.make(SHED, [{"tool": "Saw", "teeth": 3}])
    saw = named(shelf)
    shelf.update({"teeth": 4})
    shelf.update({"teeth": 4})
    assert shelf.same(saw)["retained"] == 1
    # The same content with a stated time is a revision.
    shelf.update({"teeth": 4}, effective_at="2026-02-01")
    stated = shelf.same(saw)
    assert stated["retained"] == 2 and stated["revisions"][0]["effective_basis"] == "stated"


def test_a_row_that_was_taken_back_keeps_its_history(shelf):
    shelf.make(SHED, [{"tool": "S\u00e4ge \"fine\"", "teeth": 3}, {"tool": "Awl"}])
    name = "S\u00e4ge \"fine\""
    saw, by_name = named(shelf, name), {"collection": TOOLS, "natural_key": {"tool": "Sa\u0308ge \"fine\""}}
    shelf.write("update", collection=TOOLS, item_id=shelf.id(name), changes={"teeth": 4})
    old_id = shelf.id(name)
    assert shelf.same(by_name) == shelf.same(saw)
    shelf.write("retract", collection=TOOLS, item_id=old_id)
    gone = shelf.same(saw)
    assert [revision["operation"] for revision in gone["revisions"]] == ["retract", "update"]
    assert gone["revisions"][0]["after_item_hash"] is None
    assert shelf.same(by_name) == gone
    # Its id names a current row only.
    assert shelf.refused({"collection": TOOLS, "item_id": old_id}) == "name_unresolved"
    shelf.write("append", collection=TOOLS, item={"tool": name, "teeth": 9})
    back = shelf.same(by_name)
    assert back["retained"] >= 2 and shelf.same(saw) == back
    shelf.write("update", collection=TOOLS, item_id=shelf.id(name), changes={"teeth": 10})
    assert shelf.same(saw)["retained"] == back["retained"] + 1
    with shelf.fresh():
        shelf.walk({**saw, "limit": 1})


def test_a_version_belongs_to_the_manifest_of_its_time(shelf):
    """A field that was removed or that became another type still shows what the row said then."""
    shelf.make(SHED, [SAW])
    saw = named(shelf)
    shelf.update({"note": TREE, "weight": 3})
    shelf.write("update", collection=TOOLS, item_id=shelf.id(), changes={"teeth": 5}, delete_fields=["note", "grip"])
    assert shelf.same(saw)["revisions"][0]["prior"]["values"]["note"] == TREE, "a text is shown as it is"
    shelf.revise(SHED.replace("    note: {type: string}\n", "    zinc: {type: boolean}\n    note: {type: link}\n    aged: {type: string}\n")
                 .replace("    grip: {type: enum, enum: [wood, steel]}\n", ""))
    assert shelf.same(saw)["revisions"][0]["prior"]["values"]["note"] == TREE.replace("exomem", "evermatter")
    before = shelf.same(saw)
    assert before["revisions"][-1]["prior"]["values"]["note"] == SAW["note"]
    shelf.update({"zinc": True, "aged": "yes"})
    shelf.update({"zinc": False})
    found = shelf.walk({**saw, "limit": 2})
    assert found[-1]["prior"]["values"]["grip"] == "wood" and found[0]["prior"]["values"]["zinc"] is True
    shelf.same({"collection": TOOLS, "natural_key": {"tool": "Saw"}})
    with shelf.fresh():
        assert shelf.walk(saw) == found


def test_a_stated_time_and_its_correction(shelf):
    shelf.make(SHED, [{"tool": "Saw", "note": "Shelf A", "grip": "wood"}])
    saw = named(shelf)
    moved = shelf.update({"note": "Shelf B"}, effective_at="2026-03-01")
    shelf.update({"note": "Shelf C", "grip": "steel"}, effective_at="2026-03-07T10:00:00+01:00")
    # A time before the last one is a point of the past, and the row keeps its present value.
    late = shelf.update({"note": "Shelf B2"}, effective_at="2026-03-05")
    page = shelf.same(saw)
    assert page["revisions"][0]["placements"] == {"note": "past"} and page["revisions"][0]["past_values"] == {"note": "Shelf B2"}
    shelf.update({"note": "Shelf D"}, corrects=late)
    shelf.update({}, corrects=moved, effective_at="2026-02-27T08:00:00.25Z")
    newest = shelf.last()
    shelf.update({"note": "Shelf E"}, corrects=newest)
    found = shelf.walk({**saw, "limit": 2})
    assert found[0]["corrects"] == newest and found[0]["effective_basis"] == "stated"
    assert [later["transition_id"] for later in found[1]["replaced_by"]] == [found[0]["transition_id"]]
    assert sum(bool(revision["replaced_by"]) for revision in found) >= 3
    shelf.update({"note": None})
    with shelf.fresh():
        shelf.walk({**saw, "limit": 1})


def test_a_plan_shows_the_earlier_versions_of_an_item(shelf):
    path = f"{shelf.base}Planning/Roadmap/_collection.md"
    manifest = planning_manifest().replace("markdown-items", "sqlite")
    shelf.write("create", "plan_memory", manifest_path=path, manifest_text=manifest)
    for title in ("Build a bench", "Paint the shed"):
        shelf.write("add", "plan_memory", collection=PLANNING_ID, body="Buy oak.\n",
                    item={"title": title, "status": "candidate", "commitment": "uncommitted"})
    row = next(row for row in shelf.rows(PLANNING_ID, "plan_memory") if row["title"] == "Build a bench")
    bench = {"collection": PLANNING_ID, "plan_id": row["plan_id"]}
    assert shelf.same(bench, "plan_memory")["retained"] == 0
    for change in ({"changes": {"title": "Build a long bench"}}, {"body": "Buy ash, not oak.\n\n- [ ] sand it\n"}):
        held = next(held for held in shelf.rows(PLANNING_ID, "plan_memory") if held["plan_id"] == row["plan_id"])
        shelf.write("update", "plan_memory", collection=PLANNING_ID, item_id=held["id"], **change)
    found = shelf.walk({**bench, "limit": 1}, "plan_memory")
    assert [revision["prior"]["values"]["title"] for revision in found] == ["Build a long bench", "Build a bench"]
    assert "oak" in found[0]["prior"]["body"]
    assert shelf.same({**bench, "collection": path}, "plan_memory")["retained"] == 2
    # Each leaf reads its own kind of collection.
    assert shelf.refused({"collection": PLANNING_ID, "item_key": row["plan_id"]}) == "collection_shape"
    assert shelf.refused({"collection": PLANNING_ID, "item_key": row["plan_id"]}, "plan_memory") == "args_unported"
    assert shelf.refused({**bench, "plan_id": "none"}, "plan_memory") == "name_unresolved"


def test_rows_changed_in_one_call_and_natural_keys_of_every_type(shelf):
    rows = [{"tool": name, "teeth": at} for at, name in enumerate(("Saw", "Awl", "Plane"))]
    shelf.make(SHED, rows)
    guard = shelf.read("inspect", collection=TOOLS)["lifecycle_guards"]["expected_container_hash"]
    batch = [{**row, "teeth": row["teeth"] + 5} for row in rows[:2]] + [{"tool": "Vise"}]
    source = f"{shelf.base}Sources/Tool list.md"
    save(shelf.root, source, f"---\ntype: source\nexomem_id: {TREE.rsplit('/', 1)[1]}\n---\n\nThe list on the shed door.\n")
    done = shelf.write("bulk_upsert", collection=TOOLS, expected_container_hash=guard, source=source,
                       rows=[{"item": row} for row in batch])
    assert done.get("committed", True), done
    with closing(shelf.store()) as store:
        bound = store.execute("SELECT COUNT(*) FROM version_source_bindings").fetchone()[0]
    assert bound, "control: the proof reads the Source that a row cites"
    changed = shelf.same(named(shelf))["revisions"][0]
    other = shelf.same(named(shelf, "Awl"))["revisions"][0]
    assert changed["version"] == other["version"] and changed["prior"] != other["prior"]
    assert shelf.same(named(shelf, "Vise"))["retained"] == 0

    bed = {"plant": "Che\u0302ne", "day": "2026-04-01", "moment": "2026-04-01T09:30:00.500Z", "bed": 3, "page": TREE}
    shelf.make(BEDS, [{**bed, "height": 1}], "Garden beds")
    row = shelf.rows(PLANTS)[0]
    shelf.write("update", collection=PLANTS, item_id=row["id"], changes={"height": 1.5})
    page = shelf.same({"collection": PLANTS, "item_key": row["record_id"]})
    for spelled in (bed, {**bed, "plant": "Ch\u00eane", "moment": "2026-04-01 09:30:00.500000+00:00"},
                    {**bed, "page": TREE.replace("exomem", "evermatter")}):
        assert shelf.same({"collection": PLANTS, "natural_key": spelled}) == page
    for name, value in (("moment", "20260401T093000.5Z"), ("bed", [3]), ("bed", None), ("day", 20260401), ("plant", "\U00010d40")):
        assert shelf.refused({"collection": PLANTS, "natural_key": {**bed, name: value}}) == "args_unported"
    assert shelf.refused({"collection": PLANTS, "natural_key": {**bed, "bed": 4}}) == "name_unresolved"
    assert shelf.refused({"collection": PLANTS, "natural_key": {"plant": "Oak"}}) == "args_unported"


@pytest.mark.parametrize("encoding", ["json-v1", "typed-v1", "typed-v2"])
def test_every_encoding_of_a_version(shelf, encoding):
    migrate = typed_storage.migrate_batch

    def held(writer, collection_id, fields, **options):
        # An empty collection wants its layout at once, and a later batch says that it goes on.
        if encoding == "json-v1":
            return "ready" if options["limit"] == 1 else "building"
        return migrate(writer, collection_id, fields, **{**options, "encoding": encoding})

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(typed_storage, "migrate_batch", held)
        shelf.make(SHED, [SAW, {"tool": "Awl"}])
        saw = named(shelf)
        shelf.update({"weight": 1, "maker": {"town": "York"}, "pages": [TREE]})
        shelf.update({"teeth": 4, "sharpened": None}, effective_at="2026-03-01")
        limit = time.monotonic() + 60
        while True:
            with closing(shelf.store()) as store:
                now = store.execute("SELECT encoding FROM collections WHERE collection_id=?", (TOOLS,)).fetchone()[0]
            if now == encoding:
                break
            assert time.monotonic() < limit, now
            time.sleep(0.05)
        assert shelf.same(saw)["retained"] == 2
        shelf.update({"weight": 1e15 if encoding == "typed-v2" else 1e21, "teeth": -5, "maker": {"town": "Hull", "opened": "2001-01-01"}})
        shelf.update({"lent": True})
        with shelf.fresh():
            assert len(shelf.walk({**saw, "limit": 3})) == 4


def damaged(shelf, table, statement, undo):
    """The store with one change that no writer made, and as it was afterwards."""
    @contextmanager
    def held():
        with closing(shelf.store()) as store:
            triggers = store.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (table,)).fetchall()
            for name, _ in triggers:
                store.execute(f'DROP TRIGGER "{name}"')
            assert store.execute(*statement).rowcount == 1
            store.commit()
            try:
                yield
            finally:
                assert store.execute(*undo).rowcount == 1
                for _, sql in triggers:
                    store.execute(sql)
                store.commit()
    return held()


def test_a_store_with_one_changed_byte_gives_no_history(shelf):
    """An engine that trusts the store's own mark, or that proves less than Python does, shows a past that never was."""
    shelf.make(SHED, [{"tool": "Saw", "teeth": 1}, {"tool": "Awl"}])
    shelf.update({"teeth": 2})
    shelf.update({"teeth": 3}, effective_at="2026-03-01")
    shelf.update({"note": "Bent"}, "Awl")
    saw = named(shelf)
    whole = shelf.same(saw)

    # Python's service that proves the store from its first commit, as one that has just started does.
    verify = history.verify

    def unremembered(conn, collection_id, *, proofs=None, **options):
        return verify(conn, collection_id, **options)

    def one(sql, *bound):
        with closing(shelf.store()) as store:
            return store.execute(sql, bound).fetchone()

    changed = one("SELECT e.txn_id,e.ordinal,e.hash_before,e.hash_after,e.row_id,t.why,t.event_hash,t.store_head_hash "
                  "FROM audit_effects e JOIN txns t ON t.txn_id=e.txn_id JOIN item_rows i ON i.row_id=e.row_id "
                  "WHERE i.item_key=? AND e.version_before IS NOT NULL ORDER BY e.txn_id LIMIT 1", saw["item_key"])
    txn, ordinal, before, after, row_id, why, event, head = changed

    def flip(text):
        return ("0" if text[0] != "0" else "1") + text[1:]

    effect, single = " WHERE txn_id=? AND ordinal=?", " WHERE txn_id=?"
    cases = {
        "the hash before": ("audit_effects", "hash_before", effect, (txn, ordinal), flip(before), before),
        "the hash after": ("audit_effects", "hash_after", effect, (txn, ordinal), flip(after), after),
        "the reason": ("txns", "why", single, (txn,), why + ".", why),
        "the event": ("txns", "event_hash", single, (txn,), flip(event), event),
        "the head of a commit": ("txns", "store_head_hash", single, (txn,), flip(head), head),
    }
    stored = one("SELECT value FROM store_meta WHERE key='store_head_hash'")[0]
    cases["the head of the store"] = ("store_meta", "value", " WHERE key='store_head_hash'", (), flip(stored), stored)
    named_head, generation = one("SELECT audit_head,generation FROM collections WHERE collection_id=?", TOOLS)
    mine = " WHERE collection_id=?"
    cases["the head of the collection"] = ("collections", "audit_head", mine, (TOOLS,), flip(named_head), named_head)
    point = one("SELECT effective_at FROM version_effective WHERE row_id=?", row_id)[0]
    cases["a stated time"] = ("version_effective", "effective_at", " WHERE row_id=?", (row_id,), "2026-03-02", point)
    for name, (table, column, where, bound, bad, good) in cases.items():
        sql = f"UPDATE {table} SET {column}=?{where}"
        with damaged(shelf, table, (sql, (bad, *bound)), (sql, (good, *bound))):
            # The engine that answered before proves again what the page shows, and the heads.
            assert shelf.ask(saw).reason == "collection_shape", name
            with shelf.fresh():
                assert shelf.ask(saw).reason == "collection_shape", name
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(history, "verify", unremembered)
                assert shelf.fails(saw), name
        assert shelf.same(saw) == whole, name

    # A store whose mark says that all is proved, with a break in a row that the page does not show.
    other = one("SELECT t.txn_id,t.why FROM txns t JOIN audit_effects e ON e.txn_id=t.txn_id WHERE e.row_id<>? "
                "ORDER BY t.txn_id DESC LIMIT 1", row_id)
    sql = "UPDATE txns SET why=? WHERE txn_id=?"
    with damaged(shelf, "txns", (sql, ("Another", other[0])), (sql, (other[1], other[0]))), shelf.fresh():
        assert shelf.refused(saw) == "collection_shape"


def test_what_python_answers_goes_back_by_name(shelf, monkeypatch):
    shelf.make(SHED, [{"tool": "Saw", "teeth": 1}])
    shelf.update({"teeth": 2})
    saw = named(shelf)
    shelf.same(saw)
    for args, reason in (
        ({**saw, "limit": 0}, "args_unported"), ({**saw, "limit": 51}, "args_unported"), ({**saw, "limit": "2"}, "args_unported"),
        ({**saw, "continuation": "x"}, "args_unported"), ({**saw, "item_id": shelf.id()}, "args_unported"),
        ({"collection": TOOLS}, "args_unported"), ({"item_key": saw["item_key"]}, "args_unported"),
        ({**saw, "plan_id": "x"}, "args_unported"), ({**saw, "view": "All"}, "args_unported"),
        ({**saw, "action": "inspect"}, "args_unported"), ({**saw, "item_key": "no-such-row"}, "name_unresolved"),
        ({**saw, "item_key": "../" + saw["item_key"]}, "name_unresolved"), ({**saw, "collection": "No tools"}, "name_unresolved"),
        ({**saw, "collection": TOOLS[:-1] + "f"}, "name_unresolved"),
        ({"collection": TOOLS, "natural_key": {"tool": "Sawn"}}, "name_unresolved"),
        ({"collection": TOOLS, "item_id": "buihhxg.t5x6"}, "name_unresolved"),
        ({"collection": TOOLS, "item_id": saw["item_key"]}, "args_unported"),
    ):
        assert shelf.refused(args) == reason, args
    for change, reason in (
        ({"pending_saves": 1}, "saves_pending"), ({"store_mode": False}, "file_mode"), ({"admitted": []}, "store_closed"),
        ({"released": False}, "governance"), ({"forgotten": True}, "governance"), ({"type_version": 99}, "collection_shape"),
    ):
        assert shelf.refused(saw, change=lambda past, change=change: {**past, **change}) == reason, change
    # A row that keeps corrections as files, a folder that is a link, and a rule.
    kept = shelf.root / record_history.history_root() / TOOLS / saw["item_key"]
    kept.mkdir(parents=True)
    assert shelf.refused(saw) == "vault_layout"
    kept.rmdir()
    kept.symlink_to(shelf.root)
    assert shelf.refused(saw) == "vault_layout"
    kept.unlink()
    shelf.same(saw)
    rules = shelf.root / shelf.base / "_Governance"
    rules.mkdir(exist_ok=True)
    (rules / "Shelf rule.yaml").write_text("a rule")
    assert shelf.refused(saw) == "governance"


@pytest.mark.parametrize("line,odd", [
    ("lifecycle: active", "lifecycle: &state active"),
    ("schema_version: 1", "schema_version: &version 1"),
    ("semantic_profile: records", "semantic_profile: !!str records"),
    ("lifecycle: active", "lifecycle:\n  active"),
])
def test_a_header_of_an_unusual_shape_goes_back(shelf, line, odd):
    """Python reads the header in one way, and the engine never guesses another one."""
    shelf.make(SHED.replace(line, odd), [{"tool": "Saw", "teeth": 1}])
    shelf.update({"teeth": 2})
    args = {"collection": TOOLS, "item_key": shelf.key()}
    assert shelf.python(args)["retained"] == 1
    assert shelf.refused(args) == "collection_shape"
    shelf.make(BEDS, [{"plant": "Oak", "day": "2026-04-01", "moment": "2026-04-01T09:30:00Z", "bed": 1, "page": TREE}], "Garden beds")
    shelf.same({"collection": PLANTS, "item_key": shelf.rows(PLANTS)[0]["record_id"]})
