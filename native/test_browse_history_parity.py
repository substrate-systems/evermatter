"""Browse and inspect collections whose history has pages, through Python and through the built read engine.

Python is the oracle: it counts and names `_history.md` and `_history/0001.md` only while their bytes are the render of
the collection's events of now, and it proves the whole chain of events first. The engine gives the same JSON text, or it
refuses by a named reason. Each test names what the engine must serve and each refusal that it expects. Every vault is
built in both layouts.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_browse_history_parity.py``
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from contextlib import closing, contextmanager

import pytest
import test_browse_parity
from test_browse_collections_parity import (
    HAMMER,
    NOTE,
    SEEN,
    TOOLS,
    VIEWS,
    WALKS,
    files,
    manifest,
    settle,
    stock,  # noqa: F401
)
from test_browse_parity import names, shelf  # noqa: F401
from test_collection_inspect_parity import engine_inspect, python_inspect, same_bytes, started
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_query_records_parity import call, published, revise
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import save

from evermatter import mutation_terminal, read_door_lookups, records
from evermatter.collection_store import (
    admission,
    connection,
    conversion,
    history,
    preview,
    runtime,
    writer,
)
from evermatter.governance import egress

pytestmark = pytest.mark.timeout(400)

MAIN = "_history.md"

#: Reasons with every mark that a page could keep, change or drop.
WHYS = ["Two\nlines", "a\r\nb\rc", "a\ttab, a \u2028 and a \x0b", "na\u00efve \u65e5\u672c \U0001fa9a", "[[Oak]] # not | a link", "  spaces  "]


def cid(number: int) -> str:
    return f"00000000-0000-4000-8000-0000000000{number:02}"


class Archive:
    """The collections of one vault, which the store has kept from their first event on."""

    def __init__(self, shelf) -> None:  # noqa: F811
        self.shelf, self.root, self.folder = shelf, shelf.root, f"{shelf.base}Records"

    def path(self, name: str) -> str:
        return f"{self.folder}/{name}/_collection.md"

    def run(self, work):
        """Run ``work(client)`` on the service's own loop."""
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(test_browse_parity, "collection", lambda client, *_args: work(client))
            return self.shelf.collection("", "", [])

    def write(self, action: str, name: str, **args) -> dict:
        return self.run(lambda client: call(
            client, "record_memory", {"action": action, "collection": self.path(name), "why": f"{action} a row", **args}))

    def make(self, name: str, text: str, rows: list[dict]) -> None:
        """Create a collection in the store. An earlier release also made those whose rows have files there."""
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(records, "require_store_storage", lambda _manifest: None)
            patch.setattr(admission, "require_summary_manifest", lambda *_args: None)
            patch.setattr(runtime, "summary_create", lambda *_args: True)
            self.shelf.collection(self.path(name), text, rows)

    def on_store(self, work):
        """Run ``work(writer)`` on the store's thread, which saves without a call for each."""
        return runtime._server(self.root).call(lambda: work(preview.bound_writer(self.root)))  # noqa: SLF001

    def rows(self, name: str) -> list[dict]:
        return self.run(lambda client: call(
            client, "query_records", {"collection": self.path(name), "options": {"detail": "full"}}))["rows"]

    def id(self, name: str, tool: str) -> str:
        return next(row["id"] for row in self.rows(name) if row["tool"] == tool)

    def store(self) -> sqlite3.Connection:
        return sqlite3.connect(connection.store_path(self.root), timeout=30)

    def ask(self, sql: str, *bound) -> list[tuple]:
        with closing(self.store()) as store:
            return store.execute(sql, bound).fetchall()

    def file(self, name: str, page: str = MAIN):
        return self.root / self.folder / name / page

    def settle(self) -> None:
        asyncio.run(published(self.root))
        # The service publishes as well, by a clock of its own. A round that finds a new page of a history leaves it to
        # a later one.
        for _attempt in range(100):
            if not self.ask("SELECT 1 FROM projection_state WHERE state!='current'"):
                break
            self.leased(lambda store: store.reconcile_views())
        settle(self.shelf)

    def leased(self, work):
        """Run ``work(writer)`` as the service's own upkeep, under its lease."""
        server = runtime._server(self.root)  # noqa: SLF001
        return self.on_store(lambda store: server._write(lambda: work(store)))  # noqa: SLF001

    def compared(self, *collections: str, pages: tuple[str, ...] = (MAIN,)) -> None:
        """The list and the overview of each collection's folder, of the folder above and of the vault, once all is
        published. Every one is served, and names the pages of the history."""
        self.settle()
        for name in collections:
            folder = f"{self.folder}/{name}"
            assert set(pages) == {
                str(file.relative_to(self.root / folder)) for file in (self.root / folder).rglob("*.md")
                if file.name == MAIN or file.parent.name == "_history"}, name
            assert MAIN in names(*self.shelf.pages({"path": folder}))
            listed = {entry["path"] for page in self.shelf.pages({"path": folder, "recursive": True}) for entry in page["entries"]}
            assert {f"{folder}/{page}" for page in pages} <= listed
            if len(pages) > 1:
                assert len(names(*self.shelf.pages({"path": f"{folder}/_history"}))) == len(pages) - 1
            self.shelf.same({"path": folder})
            told = {record["path"] for record in self.shelf.engine({"path": folder}).records}
            assert {f"{folder}/{page}" for page in pages} | {self.path(name)} <= told, "a record for each page that counts"
        for path in dict.fromkeys((self.folder, self.shelf.base.rstrip("/"), "")):
            self.shelf.same({"path": path})
            self.shelf.pages({"path": path, "recursive": True, "limit": 200})

    def refused(self, name: str, reason: str = "collection_shape", **frame) -> None:
        """No list or overview that holds the collection's folder is served."""
        for path in dict.fromkeys((f"{self.folder}/{name}", self.folder, "")):
            self.shelf.refused({"path": path}, reason, **frame)
            self.shelf.refused({"path": path, "mode": "list", "recursive": True, "limit": 200}, reason, **frame)

    def inspected(self, number: int) -> dict:
        """Python's inspection, which the engine must serve byte for byte."""
        args = {"action": "inspect", "collection": cid(number)}
        for _attempt in range(100):
            oracle = self.run(lambda client: python_inspect(client, args))
            served = engine_inspect(self.shelf.client, self.root, args)
            if served.reason != "due_state_behind" and self.run(lambda client: python_inspect(client, args)) == oracle:
                break
            # Python has not yet counted the pages that wait for a row at this commit.
            time.sleep(0.1)
        same_bytes(oracle, served, args)
        self.told = {record["path"] for record in served.records}
        return oracle

    @contextmanager
    def unpublished(self):
        """No view of a collection is published inside this, so what a save queues waits."""
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(writer.CollectionWriter, "_publication_refused", lambda *_args: True)
            # A round that began before this has ended when the store's thread takes the next call.
            self.on_store(lambda _writer: None)
            yield

    @contextmanager
    def damaged(self, table: str, column: str, where: str, change):
        """The store with one value that no writer wrote, and then as it was."""
        with closing(self.store()) as store:
            (value,), = store.execute(f"SELECT {column} FROM {table} WHERE {where}").fetchall()

            def put(value) -> None:
                with store:
                    guards = store.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (table,)).fetchall()
                    for name, _sql in guards:
                        store.execute(f'DROP TRIGGER "{name}"')
                    assert store.execute(f"UPDATE {table} SET {column}=? WHERE {where}", (value,)).rowcount == 1
                    for _name, sql in guards:
                        store.execute(sql)

            put(change(value))
            try:
                yield
            finally:
                put(value)


@pytest.fixture
def archive(shelf):  # noqa: F811
    return Archive(shelf)


def works(number: int, title: str) -> str:
    """A collection of the summary view, which is what a new one is."""
    return manifest(TOOLS, number, title, strategy="sqlite")


def test_each_layout_shows_the_page_of_its_rows(archive):
    """An event links the page that each of its rows has now: its own, the log, or the collection's."""
    archive.make("Works", works(21, "Works").replace("item_schema:\n", VIEWS.format() + "item_schema:\n"), [HAMMER, {"tool": "Saw"}])
    archive.make("Tools", manifest(TOOLS, 11, "Tools"), [HAMMER, {"tool": "Saw"}])
    archive.make("Walks", manifest(WALKS, 14, "Walks"), SEEN[:3])
    archive.make("Bare", works(22, "Bare"), [])
    layouts = set(archive.ask("SELECT layout,view_mode FROM collections"))
    assert layouts == {("markdown-items", "summary"), ("markdown-items", "items"), ("markdown-log", "items")}
    archive.compared("Works", "Tools", "Walks", "Bare")
    shown = {name: archive.file(name).read_text() for name in ("Works", "Tools", "Walks", "Bare")}
    assert f"- [[{archive.path('Works')}]]" in shown["Works"] and f"- [[{archive.folder}/Tools/Items/" in shown["Tools"]
    assert f"- [[{archive.folder}/Walks/Log.md]]" in shown["Walks"] and "- [[" not in shown["Bare"]
    # The two layouts with a file for the rows take changes too.
    archive.write("update", "Tools", item_id=archive.id("Tools", "Saw"), changes={"note": "oiled"})
    archive.write("append", "Walks", item=SEEN[4])
    archive.compared("Tools", "Walks")
    assert archive.file("Tools").read_text().count("- [[") == 3

    # A collection that changes its layout gives its earlier events the page that its rows have since then.
    done = conversion.convert(archive.root, cid(11), why="Keep the tools in one page")
    assert done, "converted"
    archive.settle()
    listed = archive.shelf.same({"path": f"{archive.folder}/Tools", "mode": "list"})
    assert MAIN in names(listed) and "/Items/" not in archive.file("Tools").read_text()
    assert archive.file("Tools").read_text().count(f"- [[{archive.path('Tools')}]]") == 3


def test_every_kind_of_save_is_an_event_as_python_shows_it(archive):
    archive.make("Works", works(21, "Works"), [{"tool": "Saw", "count": 1}, {"tool": "Adze", "count": 1}, {"tool": "Rake"}])
    archive.compared("Works")
    with pytest.MonkeyPatch.context() as patch:
        # No save of now takes a line end in its reason. The page renders one that a store may hold.
        patch.setattr(records, "_validate_why", lambda _why: None)
        for number, why in enumerate(WHYS):
            archive.write("append", "Works", item={"tool": f"T {number}"}, why=why)
    archive.compared("Works")
    text = archive.file("Works").read_bytes().decode()
    assert "Reason: Two lines\n" in text and "\u2028" in text and "\U0001fa9a" in text

    # A change, and the change back.
    for count in (2, 1):
        archive.write("update", "Works", item_id=archive.id("Works", "Saw"), changes={"count": count})
    archive.write("retract", "Works", item_id=archive.id("Works", "Adze"))
    archive.compared("Works")
    archive.write("append", "Works", item={"tool": "Adze", "count": 7})
    # Several rows in one save, each with its link.
    source = f"{archive.shelf.base}Sources/Tool list.md"
    save(archive.root, source, f"---\ntype: source\nexomem_id: {cid(77)}\n---\n\nThe list on the shed door.\n")
    guard = archive.run(lambda client: call(client, "record_memory", {"action": "inspect", "collection": cid(21)}))
    archive.write("bulk_upsert", "Works", source=source,
                  expected_container_hash=guard["lifecycle_guards"]["expected_container_hash"],
                  rows=[{"item": {"tool": tool, "count": 9}} for tool in ("Saw", "Adze", "Level")])
    archive.compared("Works")
    assert archive.file("Works").read_text().split("\n## ")[1].count("- [[") == 3

    # Stated times, a correction that inherits one, and one that states another.
    archive.write("update", "Works", item_id=archive.id("Works", "Saw"), changes={"note": "Shelf A"}, effective_at="2026-03-01")
    moved = archive.ask("SELECT transition_id FROM txns ORDER BY txn_id DESC LIMIT 1")[0][0]
    archive.write("update", "Works", item_id=archive.id("Works", "Saw"), changes={"note": "Shelf B"}, corrects=moved)
    moved = archive.ask("SELECT transition_id FROM txns ORDER BY txn_id DESC LIMIT 1")[0][0]
    archive.write("update", "Works", item_id=archive.id("Works", "Saw"), changes={}, corrects=moved,
                  effective_at="2026-02-27T08:00:00.25+01:00")
    archive.compared("Works")
    assert archive.file("Works").read_text().count("\nEffective: ") >= 3

    # A revised manifest, and a save after it.
    text = works(21, "Works").replace("    note: {type: string}\n", "    note: {type: string}\n    shelf: {type: string}\n")
    archive.run(lambda client: revise(client, archive.path("Works"), text))
    archive.write("append", "Works", item={"tool": "Vise", "shelf": "low"})
    archive.compared("Works")
    # The protocol's own transitions are no events, and stay out of the count of the pages.
    before = archive.file("Works").read_bytes()
    for operation in sorted(mutation_terminal.CONTROL_OPERATIONS):
        archive.leased(lambda held, operation=operation: held.record_control_transition(
            operation, {cid(21): {"counts": {}, "ids": {}}}, why="No event"))
    archive.compared("Works")
    assert archive.file("Works").read_bytes() == before
    archive.shelf.refused({"path": f"{archive.folder}/Works"}, "collection_shape", change=lambda state: {**state, "controls": []})
    archive.inspected(21)


def events(archive, number: int = 21) -> int:
    return archive.ask("SELECT count(*) FROM txns WHERE collection_id=?", cid(number))[0][0]


def grow(archive, count: int) -> None:
    """Save rows until the collection has this many events."""
    def work(store) -> None:
        for number in range(held, min(held + 100, count)):
            guard, _version = store.current_guards(cid(21))
            store.append_record(cid(21), item={"tool": f"Tool {number}"}, expected_container_hash=guard, why=f"Event {number}")

    while (held := events(archive)) < count:
        archive.on_store(work)
    assert events(archive) == count


def test_a_long_history_has_pages_that_count_from_its_first_event(archive, release):  # noqa: F811
    main, page = history.MAIN_ENTRIES, history.PAGE_ENTRIES
    archive.make("Works", works(21, "Works"), [])
    archive.make("Tools", manifest(TOOLS, 11, "Tools"), [HAMMER])
    numbered: dict[str, bytes] = {}
    for count, pages in ((main, 0), (main + 1, 1), (main + page, 1), (main + page + 1, 2), (main + 2 * page + 1, 3)):
        grow(archive, count - 1)
        archive.settle()
        # The save that fills or opens a page, while its pages wait.
        with archive.unpublished():
            grow(archive, count)
            archive.inspected(21)
            waiting = {path for path, in archive.ask("SELECT path FROM projection_state WHERE state='pending' AND kind='history'")}
            assert f"{archive.folder}/Works/{MAIN}" in waiting
            archive.refused("Works")
        paths = [f"_history/{number:04}.md" for number in range(1, pages + 1)]
        archive.compared("Works", pages=(MAIN, *paths))
        now = {path: archive.file("Works", path).read_bytes() for path in paths}
        # A page that is full stays as it is.
        full = {path: data for path, data in numbered.items() if data.count(b"\n## ") == page}
        assert full.items() <= now.items(), count
        numbered = now
    assert [data.count(b"\n## ") for data in numbered.values()] == [page, page, 1]
    archive.inspected(21)

    # Another engine that has proved nothing yet.
    warm = archive.shelf.client
    with started(release) as archive.shelf.client:
        archive.compared("Works", pages=(MAIN, *paths))
    archive.shelf.client = warm

    # A page of the middle that somebody edited, and a name that no page of this history has.
    with archive.unpublished():
        folder = f"{archive.folder}/Works/_history"
        middle = archive.file("Works", paths[1])
        middle.write_bytes(numbered[paths[1]].replace(b"Event 600", b"Event 601"))
        assert middle.name not in names(archive.shelf.python({"path": folder, "mode": "list"}))
        archive.shelf.refused({"path": folder}, "collection_shape")
        archive.refused("Works")
        middle.write_bytes(numbered[paths[1]])
        archive.shelf.same({"path": folder})
        for name in ("0004.md", "0000.md", "1.md", "note.md"):
            extra = archive.file("Works", f"_history/{name}")
            extra.write_bytes(numbered[paths[0]])
            assert name not in names(archive.shelf.python({"path": folder, "mode": "list"}))
            archive.shelf.refused({"path": folder, "mode": "list"}, "collection_shape")
            extra.unlink()
        # The store may say that such a page is published, or that it waits.
        archive.file("Works", "_history/0004.md").write_bytes(numbered[paths[0]])
        with closing(archive.store()) as store, store:
            store.execute("INSERT INTO projection_state(path,collection_id,kind,published_sha256,state) "
                          "SELECT ?,collection_id,kind,published_sha256,state FROM projection_state WHERE path=?",
                          (f"{folder}/0004.md", f"{folder}/0001.md"))
        assert "0004.md" not in names(archive.shelf.python({"path": folder, "mode": "list"}))
        archive.shelf.refused({"path": folder, "mode": "list"}, "collection_shape")


def test_a_page_that_is_not_the_render_hands_the_call_back(archive):
    archive.make("Works", works(21, "Works"), [{"tool": "Saw"}])
    archive.make("Tools", manifest(TOOLS, 11, "Tools"), [HAMMER])
    archive.compared("Works", "Tools")
    whole = files(archive.shelf.same({"path": archive.folder}))
    page = archive.file("Works")
    text = page.read_bytes()
    with archive.unpublished():
        for changed in (text + b"\n", text.replace(b"\n", b"\r\n"), text.replace(b"Register", b"register"), text[:-1], b"", NOTE.encode()):
            page.write_bytes(changed)
            # Python says nothing of the file that it leaves out.
            assert files(archive.shelf.python({"path": archive.folder})) == whole - 1
            archive.refused("Works")
            archive.shelf.same({"path": f"{archive.folder}/Tools"})
        page.write_bytes(text)
        archive.shelf.same({"path": archive.folder})
        # A page under another case or another folder is none of the history's.
        for name in ("_HISTORY.md", "Items/_history.md"):
            extra = archive.file("Works", name)
            extra.write_bytes(text)
            served = archive.shelf.engine({"path": f"{archive.folder}/Works", "mode": "list", "recursive": True})
            assert (served.status, served.reason) in {("not_served", "collection_shape"), ("not_served", "name_unresolved")}, name
            extra.unlink()
        # A page that is gone is a file less for both.
        page.unlink()
        assert files(archive.shelf.same({"path": archive.folder})) == whole - 1
        assert MAIN not in names(archive.shelf.same({"path": f"{archive.folder}/Works", "mode": "list"}))
        page.write_bytes(text)

        # A save whose page waits: the old page is still on the disk, and Python no longer counts it.
        archive.write("append", "Works", item={"tool": "Awl"})
        assert files(archive.shelf.python({"path": archive.folder})) < whole
        archive.refused("Works")
        archive.shelf.same({"path": f"{archive.folder}/Tools"})
    archive.compared("Works", "Tools")


def test_an_inspection_counts_a_page_that_waits_by_its_bytes(archive):
    archive.make("Works", works(21, "Works"), [{"tool": "Saw"}])
    archive.settle()
    rest = archive.inspected(21)
    history_page = f"{archive.folder}/Works/{MAIN}"

    def waiting(reply: dict) -> int:
        return reply["projection"]["pending_views"]

    assert waiting(rest) == 0
    with archive.unpublished():
        with closing(archive.store()) as store, store:
            store.execute("UPDATE projection_state SET state='pending' WHERE path=?", (history_page,))
        # It was queued, and it reads as the published one.
        assert waiting(archive.inspected(21)) == 0
        archive.write("append", "Works", item={"tool": "Awl"})
        changed = waiting(archive.inspected(21))
        assert changed >= 1
        assert archive.told == egress.full_release_among(archive.root, archive.told), "the door lets the reply go"
        with closing(archive.store()) as store, store:
            store.execute("UPDATE projection_state SET published_sha256=NULL WHERE path=?", (history_page,))
        assert waiting(archive.inspected(21)) == changed
        # A page that this history does not have.
        with closing(archive.store()) as store, store:
            store.execute("INSERT INTO projection_state(path,collection_id,kind,state) VALUES(?,?,'history','pending')",
                          (f"{archive.folder}/Works/_history/0001.md", cid(21)))
        args = {"action": "inspect", "collection": cid(21)}
        served = engine_inspect(archive.shelf.client, archive.root, args)
        assert (served.status, served.reason) in {("not_served", "collection_shape")}
        archive.shelf.served += 1


def test_a_chain_that_does_not_hold_hands_back_what_rests_on_it(archive, release):  # noqa: F811
    archive.make("Works", works(21, "Works"), [{"tool": "Saw"}, {"tool": "Awl"}])
    archive.make("Tools", manifest(TOOLS, 11, "Tools"), [HAMMER])
    archive.compared("Works", "Tools")
    warm = archive.shelf.client

    def other(value):
        return value + "." if " " in value else ("0" if value[0] != "0" else "1") + value[1:]

    mine = f"collection_id='{cid(21)}'"
    first = f"txn_id=(SELECT min(txn_id) FROM txns WHERE {mine} AND operation='append')"
    last = f"txn_id=(SELECT max(txn_id) FROM txns WHERE {mine})"
    for table, column, where in (("txns", "why", first), ("txns", "event_hash", last), ("collections", "audit_head", mine)):
        with archive.damaged(table, column, where, other), started(release) as archive.shelf.client:
            archive.refused("Works")
            if column != "event_hash":
                # The chain of the store holds, and so does the other collection's.
                archive.shelf.same({"path": f"{archive.folder}/Tools"})
        archive.shelf.client = warm
    # An engine that proved the event before renders what the store says now.
    with archive.damaged("txns", "why", first, other):
        archive.refused("Works")
    archive.compared("Works", "Tools")


def test_what_changes_while_the_call_runs_is_no_part_of_an_answer(archive, engine):  # noqa: F811
    archive.make("Works", works(21, "Works"), [{"tool": f"Tool {number}"} for number in range(12)])
    archive.compared("Works")
    folder = f"{archive.folder}/Works"
    looks = engine[1].with_name("looks")
    reasons = []
    for count in range(0, 200, 7):
        looks.write_text(str(count))
        served = archive.shelf.engine({"path": folder})
        reasons.append(served.reason)
        if served.status == "served":
            assert json.dumps(served.reply) == json.dumps(archive.shelf.python({"path": folder}))
    looks.unlink()
    assert set(reasons) == {"deadline", None} and reasons.count("deadline") > 3

    with archive.unpublished():
        def save_a_row(state: dict) -> dict:
            archive.write("append", "Works", item={"tool": "Late saw"})
            return state

        archive.shelf.refused({"path": folder}, "collection_shape", change=save_a_row)
    archive.compared("Works")

    # A policy that comes after the frame was made.
    def restrict(state: dict) -> dict:
        archive.shelf.file(f"{archive.shelf.base}_Governance/scopes/tools.yaml",
                           'governance_version: 1\nid: tools\nname: Tools\npaths: ["Records/**"]\n')
        return state

    archive.shelf.refused({"path": folder}, "governance", change=restrict)


def test_an_imported_history_is_left_to_python(archive, stock):  # noqa: F811
    folder = stock({"Tools": (manifest(TOOLS, 11, "Tools"), [HAMMER]), "Walks": (manifest(WALKS, 14, "Walks"), SEEN[:1])})
    # An import makes no page of the history. The first save after it does.
    archive.shelf.same({"path": folder})
    archive.write("append", "Tools", item={"tool": "Saw"})
    archive.settle()
    assert "legacy_import" in archive.file("Tools").read_text()
    assert MAIN in names(archive.shelf.python({"path": f"{folder}/Tools", "mode": "list"}))
    archive.refused("Tools")
    archive.shelf.same({"path": f"{folder}/Walks"})


def test_rows_with_a_class_and_a_type_of_the_owner_alone_are_left_to_python(archive):
    archive.make("Works", works(21, "Works"), [{"tool": "Saw"}])
    archive.compared("Works")
    folder = f"{archive.folder}/Works"
    classed = '{"classes":[],"projects":[],"sensitivity":["deck-log"],"tags":[]}'
    where = f"collection_id='{cid(21)}'"
    for table, column in (("item_rows", "governance_json"), ("collection_manifests", "governance_json")):
        with archive.damaged(table, column, where, lambda _value: classed):
            archive.shelf.refused({"path": folder}, "collection_shape")
    declared = "name=(SELECT type_name FROM collections)"
    with archive.damaged("collection_type_versions", "declaration_json", declared,
                         lambda text: text.replace('"default_audience":"policy"', '"default_audience":"owner"')):
        archive.shelf.refused({"path": folder}, "collection_shape")
    archive.compared("Works")


def test_letters_and_cases_of_a_name(archive):
    name = "B\u00e4ume im Hof"
    archive.make(name, works(21, "B\u00e4ume"), [{"tool": "S\u00e4ge"}])
    archive.compared(name)
    folder = f"{archive.folder}/{name}"
    for spelled in (folder.replace("\u00e4", "a\u0308"), folder.lower(), folder.replace("B\u00e4ume", "B\u00c4UME")):
        served = archive.shelf.engine({"path": spelled, "mode": "list"})
        # Python finds the folder in another spelling, or words an error; the engine leaves both to it.
        assert (served.status, served.reason) == ("not_served", "name_unresolved"), served.reply


def test_the_door_finds_a_record_for_each_page_of_a_reply(archive):
    archive.make("Works", works(21, "Works"), [{"tool": "Saw"}])
    archive.compared("Works")
    for args in ({"path": archive.folder}, {"path": f"{archive.folder}/Works", "mode": "list"}):
        served = archive.shelf.engine(args)
        assert read_door_lookups.withheld(archive.root, served) == [], args


def test_python_gives_one_answer_for_a_store_at_rest(archive):
    archive.make("Works", works(21, "Works"), [{"tool": "Saw"}])
    archive.compared("Works")
    for args in ({"path": archive.folder}, {"path": f"{archive.folder}/Works", "mode": "list"}):
        assert len({json.dumps(archive.shelf.python(args)) for _ in range(3)}) == 1
        assert len({json.dumps(archive.shelf.engine(args).reply) for _ in range(3)}) == 1
