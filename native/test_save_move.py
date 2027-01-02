"""A page that moves to another path: what the engine's transaction leaves is what Python's own commit leaves.

Python plans each change (`write_conformance.planned`). In one twin of a vault Python commits it, in the other one the
engine's transaction does, and after each step every row of the two stores is compared. The clock and the random ids of
the two are the same. The refusals and the ends of the process take one planned move and change one thing in the store.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_save_move.py``. It builds the engine
with cargo, or uses what ``EVERMATTER_SAVE_TEST_BINARY`` and ``EVERMATTER_READ_ENGINE_BINARY`` name. Run as a program, the
file is the process of one twin.
"""

from __future__ import annotations

import fcntl
import json
import os
import pickle
import shutil
import sqlite3
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any, NamedTuple

import pytest

pytestmark = pytest.mark.timeout(600)
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / folder) for folder in ("src", "tests", "benchmarks", "native")]

LAYOUTS = ("root", "nested")
OPERATION = "manage_memory_file"
#: An id that a page of this proof holds.
FIRST_ID, SECOND_ID = "0b8f2c1e-3f0a-4d52-9f0e-5a1c7d2e9b11", "6d1f7a54-92c3-4b7e-8a35-1f4e0c6b2d22"
THIRD_ID, FOURTH_ID = "2c9a4e70-5b16-4f8d-b3c2-7e0d1a6f4c33", "91e3b6d8-0f27-4c5a-9d84-3b7c2e5a8f44"
COMPOSED, DECOMPOSED = "Notes/K\u00fcbel list.md", "Notes/Pfla\u0308nzen list.md"


def note(title: str, body: str, *header: str) -> str:
    fields = "".join(f"{line}\n" for line in header)
    return f"---\ntitle: {title}\ntype: note\n{fields}---\n\n# {title}\n\n{body}"


#: The pages of the proof, by their path inside the managed folder. `{kb}` is that folder with its slash.
PAGES = {
    "Notes/Lantern oil.md": note("Lantern oil", "Fill the lantern before dusk.\n"),
    "Notes/Barrel hoops.md": note("Barrel hoops", "Six hoops hold the barrel.\n", f"evermatter_id: {FIRST_ID}"),
    "Notes/Cellar plan.md": note("Cellar plan", "Spare ones: [[Barrel hoops]].\n"),
    "Notes/Yard plan.md": note("Yard plan", "See [[Notes/Barrel hoops]] and [[Notes/Barrel hoops|them]].\n"),
    "Notes/Shed plan.md": note("Shed plan", "See [[{kb}Notes/Barrel hoops]].\n"),
    "Insights/Rope splice.md": note(
        "Rope splice", "- [finding] A long splice runs through the pulley. ^long\n- [finding] A short one jams. ^short\n",
        f"evermatter_id: {SECOND_ID}"),
    "Insights/Rope care.md": note("Rope care", "- [finding] Tar keeps the rope dry. ^tar\n\nSee [[Rope splice#^long]].\n",
                                   f"evermatter_id: {THIRD_ID}"),
    "Insights/Rope walk.md": note("Rope walk", "- [finding] The walk is long. ^walk\n", f"evermatter_id: {FOURTH_ID}"),
    "Notes/pulley.md": note("Block and tackle", "Two sheaves.\n"),
    "Notes/Crane plan.md": note("Crane plan", "It needs a [[Block and tackle]].\n"),
    "Notes/Oar rack.md": note(
        "Oar rack", "Eight oars.\n", "moved_from:", "  - path: {kb}Notes/Oar shelf.md # the first place", "    operation: op-0"),
    "Notes/Compost heap.md": note(
        "Compost heap", "This is [[Compost heap]], [[Notes/Compost heap#turning|itself]] and [[{kb}Notes/Compost heap]].\n\n"
        "`[[Compost heap]]` is how one writes it.\n\n## turning\n\nTwice a year.\n"),
    "Notes/Seed tray.md": note("Seed tray", "Twelve cells.\n\nSow in March.").replace("\n", "\r\n"),
    COMPOSED: note("Tub list", "Three tubs.\n"),
    DECOMPOSED: note("Plant list", "Fern and moss.\n"),
    "Notes/Tub plan.md": note("Tub plan", "See [[Notes/K\u00fcbel list]] and [[Pfla\u0308nzen list]].\n"),
    "Notes/anvil care.md": note("Anvil care", "Oil it.\n"),
    "Notes/Bellows.md": "# Bellows\n\nA page without a header, see [[Anvil care]].\n",
    "Notes/Gear/Whetstone.md": note("Whetstone", "Wet it first.\n"),
    "Notes/Chisel set.md": note("Chisel set", "Five chisels, kept by the [[Marlowe Tide Cooperative]].\n", "tags: [tools]"),
    "Notes/Loan list.md": note("Loan list", "The plane is on loan.\n", "sensitivity: [legal]"),
    "Notes/Loan notes.md": note("Loan notes", "It rests on the list.\n", 'derived_from: ["[[Loan list]]"]'),
}


class Shape(NamedTuple):
    """One move: from, to, and what else the commit does. ``entry`` names the earlier place in the page's header, ``links``
    renames the page's links to itself, and ``logs`` adds a line to the log."""

    old: str
    new: str
    entry: bool = False
    links: bool = False
    logs: bool = False
    #: What happens to the store before, in both twins.
    first: tuple[str, ...] = ()


SHAPES = {
    "without_links": Shape("Notes/Lantern oil.md", "Notes/Lantern wick.md"),
    "three_links_new_folder": Shape("Notes/Barrel hoops.md", "Notes/Cooperage/Barrel hoops.md", entry=True, logs=True),
    "units_and_relations": Shape("Insights/Rope splice.md", "Insights/Rope joint.md", entry=True),
    "source_of_relations": Shape("Insights/Rope care.md", "Notes/Gear/Rope care.md"),
    "linked_by_title": Shape("Notes/pulley.md", "Notes/Gear/pulley.md"),
    "earlier_place": Shape("Notes/Oar rack.md", "Notes/Gear/Oar rack.md", entry=True),
    "links_to_itself": Shape("Notes/Compost heap.md", "Notes/Gear/Compost bin.md", entry=True, links=True),
    "links_alone": Shape("Notes/Gear/Compost bin.md", "Notes/Leaf bin.md", links=True),
    "crlf_no_last_line_end": Shape("Notes/Seed tray.md", "Notes/Gear/Seed tray.md", entry=True),
    "crlf_bytes_kept": Shape("Notes/Gear/Seed tray.md", "Notes/Seed box.md"),
    "umlaut_composed": Shape(COMPOSED, "Notes/Gear/K\u00fcbel list.md", entry=True),
    "umlaut_decomposed": Shape(DECOMPOSED, "Notes/Gear/Pfla\u0308nzen list.md"),
    "umlaut_form_only": Shape("Notes/Gear/Pfla\u0308nzen list.md", "Notes/Gear/Pfl\u00e4nzen list.md"),
    "letter_case_only": Shape("Notes/anvil care.md", "Notes/Anvil care.md"),
    "no_header": Shape("Notes/Bellows.md", "Notes/Forge/Bellows.md", entry=True),
    "names_an_entity": Shape("Notes/Chisel set.md", "Notes/Gear/Chisel set.md", entry=True, first=(
        "UPDATE store_canonicity SET derived_from_path = '{kb}Notes/Chisel set.md' WHERE path = '{kb}Notes/Yard plan.md'",)),
    "a_class_and_who_rests_on_it": Shape("Notes/Loan list.md", "Notes/Gear/Loan list.md"),
    "back_again": Shape("Notes/Cooperage/Barrel hoops.md", "Notes/Barrel hoops.md", entry=True, logs=True),
    "relations_back_again": Shape("Insights/Rope joint.md", "Insights/Rope splice.md"),
}

#: The moves that the refusals and the ends of the process take: one with all that a commit can hold, and a bare one.
RICH, BARE = "three_links_new_folder", "without_links"
PLANS = (RICH, BARE)


# --- The process of one twin -------------------------------------------------------------------------------------------


class Hand:
    """This process's hold on the vault: its store, with no service beside it."""

    def __init__(self, work: Path, layout: str, handle: Any) -> None:
        from evermatter.collection_store import connection
        from evermatter.collection_store.writer import CollectionWriter

        self.vault, self.prefix = work / "vault", "Knowledge Base/" if layout == "nested" else ""
        self.store = connection.store_path(self.vault)
        self.writer = CollectionWriter(self.vault, handle)
        #: What commits a move in place of Python.
        self.core: Any = None

    def commit(self, reason: str = OPERATION, **change: Any) -> Any:
        from evermatter.vault_store import write

        made = write.StoreChange(write.Origin.GOVERNED, f"governed write: {reason}", **change)
        if self.core is not None and made.moves:
            from write_conformance import planned

            # A move that no plan can say, or that the core refuses, ends this twin with its reason.
            return self.core._commit(self.vault, self.writer, planned.plan(self.vault, self.writer.connection, made))
        return write.commit(self.writer, made)

    def body(self, path: str) -> bytes:
        (body,) = self.writer.connection.execute("SELECT body FROM store_pages WHERE path = ?", (path,)).fetchone()
        return bytes(body)

    def seed(self) -> None:
        """The pages of the proof, with two units of one page in relations to others."""
        from evermatter.vault_store import relationships, write

        self.commit("create_note", puts=tuple(
            write.PagePut(self.prefix + path, text.replace("{kb}", self.prefix).encode()) for path, text in PAGES.items()))
        splice, care, walk = (f"{self.prefix}Insights/Rope {name}.md" for name in ("splice", "care", "walk"))
        references = {page: f"exomem://memory/{one}" for page, one in ((splice, SECOND_ID), (care, THIRD_ID), (walk, FOURTH_ID))}
        units = [relationships.UnitIdentity(f"unit-{anchor}", page, anchor, references[page])
                 for anchor, page in (("long", splice), ("short", splice), ("tar", care), ("walk", walk))]
        edge = relationships.Relationship
        self.commit("connect_memory", relationship_change=relationships.Change(
            actor="owner", identities=tuple(units), reason="An invented link.",
            added=(edge("edge-in", "unit-tar", "supports", "unit-long"), edge("edge-out", "unit-short", "supports", "unit-walk"),
                   edge("edge-page", "unit-walk", "supports", None, splice, references[splice])),
        ))

    def change(self, shape: Shape, name: str) -> dict[str, Any]:
        """The move as Python's own command decides it."""
        import hashlib

        from evermatter import page_lineage, semantic_writes
        from evermatter import vault as vault_module
        from evermatter.vault_store import write

        old, new = self.prefix + shape.old, self.prefix + shape.new
        held = text = self.body(old).decode()
        if shape.links:
            text = semantic_writes.rewrite_wikilinks_for_move(text, old, new)[0]
        if shape.entry:
            text = page_lineage.append_entry(text, old, {"operation": f"op-{name}"})
        conn = self.writer.connection
        linked = frozenset(link.path for link in vault_module.store_inbound_wikilinks(conn, [old])[old])
        change: dict[str, Any] = {
            "moves": (write.PageMove(old, new, body=None if text == held else text.encode()),),
            "expect": {old: write.Expect(sha256=hashlib.sha256(held.encode()).hexdigest(), linked_from=linked),
                       new: write.Expect(absent=True)},
        }
        if shape.logs:
            log = self.body(f"{self.prefix}log.md")
            change["puts"] = (write.PagePut(f"{self.prefix}log.md", _logged(log.decode(), name).encode()),)
            change["expect"][f"{self.prefix}log.md"] = write.Expect(sha256=hashlib.sha256(log).hexdigest())
        return change

    def rows(self) -> tuple[Any, Any, list[Any]]:
        from evermatter import stored_rows

        with closing(stored_rows.reader(self.store)) as conn:
            rows, columns = stored_rows.read(conn, stored_rows.STORE, dict.fromkeys(stored_rows.tables(conn)))
            # The order in which the projector takes them, which no key of the table says.
            return rows, columns, conn.execute("SELECT path FROM store_projection_queue ORDER BY rowid").fetchall()


def _logged(log: str, name: str) -> str:
    from evermatter import indexes

    at = log.index(indexes.LOG_SEPARATOR) + len(indexes.LOG_SEPARATOR)
    return f"{log[:at]}\n## [2026-03-10] move | {name}\n\nMoved a page.\n\n{log[at:]}"


def twin(work: Path, layout: str, role: str, out: Path) -> None:
    """Run every shape and keep the rows after each step. The role ``plans`` stops at the plans of `PLANS`."""
    from write_conformance.sources import Sources

    with Sources(first=1000) as sources:
        from write_conformance import child, planned

        child._set_up(work, None, resident=False)
        os.environ["EVERMATTER_VAULT_PATH"] = str(work / "vault")
        from evermatter import layout as layouts
        from evermatter.collection_store import connection
        from evermatter.vault_store import projector, relationships

        layouts.bind(work / "vault")
        steps: list[tuple[str, Any]] = []
        made: Counter[str] = Counter()
        with connection.open_writer(connection.store_path(work / "vault"), lease_check=lambda: True) as handle:
            hand = Hand(work, layout, handle)

            def look(step: str) -> None:
                assert projector.drain(hand.vault, hand.writer) == {}, step
                steps.append((f"{step}, its files", hand.rows()))

            hand.seed()
            look("the pages")
            if role == "plans":
                out.mkdir()
                for name in PLANS:
                    _plan(hand, name, out / name)
                return
            # Python derives a move in a second commit and gives its revision to the files of the relations. The core has
            # one revision for both, so Python's twin takes that of the move here.
            reproject = relationships.reproject_moved
            relationships.reproject_moved = lambda tx, paths, *, revision, at: reproject(tx, paths, revision=revision - 1, at=at)
            if role == "core":
                hand.core = planned.Transaction()
            for name, shape in SHAPES.items():
                sources.step(name)
                for statement in shape.first:
                    with handle.transaction(collection_free=True) as tx:
                        tx.execute(statement.replace("{kb}", hand.prefix))
                # Python takes a page that is gone from the store for one that its file still holds, until the projector
                # has renamed the file (`read.page_source`), and then keeps a second item of its classes. The file is
                # away here while the rows are derived, as it is once the projector was the faster one.
                file, aside = hand.vault / hand.prefix / shape.old, work / "aside"
                file.rename(aside)
                made[role] += hand.commit(**hand.change(shape, name)).deleted == (hand.prefix + shape.old,)
                steps.append((name, hand.rows()))
                aside.rename(file)
                look(name)
        out.write_bytes(pickle.dumps((steps, made)))


def _plan(hand: Hand, name: str, private: Path) -> None:
    """Keep the plan of one move beside a copy of the store, for the engine to commit there as often as a test asks."""
    from write_conformance import planned

    from evermatter.vault_store import write

    change = write.StoreChange(write.Origin.GOVERNED, f"governed write: {OPERATION}", **hand.change(SHAPES[name], name))
    private.mkdir(mode=0o700)
    made = planned.plan(hand.vault, hand.writer.connection, change)
    store = private / hand.store.name
    with closing(sqlite3.connect(store)) as copy:
        hand.writer.connection.backup(copy)
        copy.execute("PRAGMA journal_mode = WAL")
    boundary = {each: str(private / each) for each in ("lock", "waiters", "holder", "generation")}
    save = {"token": "", "command": "create_note", "point": "none", "again": True}
    frame = planned.frame(store, hand.writer.connection, made, boundary, private, save=save)
    (private / "plan.json").write_text(json.dumps(frame, ensure_ascii=False), encoding="utf-8")


# --- The two twins ------------------------------------------------------------------------------------------------------


def ran(arguments: list[str], env: dict[str, str] | None = None) -> None:
    done = subprocess.run([sys.executable, *arguments], env={**os.environ, "PYTHONHASHSEED": "0", **(env or {})},
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-6000:]


def _made(place: Path, layout: str) -> None:
    """What the tests of one layout look at: the rows of both twins, and the plans.

    The product names a vault's state after its path, so each process works on a copy at the path of the build."""
    run = place / "run"
    ran(["-m", "write_conformance", "child", "--work", str(run), "--build", "open", "--layout", layout])
    run.rename(place / "kept")
    for role in ("python", "core", "plans"):
        shutil.copytree(place / "kept", run, symlinks=True)
        ran([__file__, str(run), layout, role, str(place / role)])
        run.rename(place / f"{role}-ran")


@pytest.fixture(scope="session")
def made(tmp_path_factory: pytest.TempPathFactory, save_binary: str) -> Path:
    """One folder per layout, made once for all processes of a test run."""
    shared = tmp_path_factory.getbasetemp()
    if "PYTEST_XDIST_WORKER" in os.environ:
        shared = shared.parent
    place = shared / "moves"
    with (shared / "moves.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not place.exists():
            with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(len(LAYOUTS)) as pool:
                patch.setenv("EVERMATTER_SAVE_TEST_BINARY", save_binary)
                parts = [place.with_name("moves-made") / layout for layout in LAYOUTS]
                for part in parts:
                    part.mkdir(parents=True)
                list(pool.map(_made, parts, LAYOUTS))
            (place.with_name("moves-made")).rename(place)
    return place


class Reader:
    """One twin's steps, with two kinds of values as they can be compared.

    The time of a projected file is the disk's, so it is named by the row that first held it. The change journal says
    only that a page moved, any number of times and with a random stamp, so a step gives the pages that it named.
    """

    def __init__(self) -> None:
        self.files: dict[int, str] = {}
        self.journal = 0

    def read(self, step: str, seen: tuple[Any, Any, list[Any]]) -> tuple[Any, Any, list[Any]]:
        from evermatter import lexstore

        rows, columns, queue = seen
        times = {at: name for at, name in columns.items() if "mtime_ns" in name}
        for address, row in sorted(rows.items(), key=repr):
            if address.table == "store_manifest":
                time = row[times[address.sink, address.table].index("mtime_ns")]
                self.files.setdefault(time, f"{step}: {address.key}")
        journal = sorted((address.key[0], row) for address, row in rows.items() if address.table == lexstore.CHANGE_JOURNAL)
        path = columns["store", lexstore.CHANGE_JOURNAL].index("path")
        named = sorted({row[path] for seq, row in journal if seq > self.journal})
        self.journal = max((seq for seq, _ in journal), default=self.journal)
        kept = {}
        for address, row in rows.items():
            if address.table == lexstore.CHANGE_JOURNAL:
                continue
            if at := times.get(address[:2]):
                row = tuple(self.files.get(value, value) if name == "mtime_ns" else value
                            for name, value in zip(at, row, strict=True))
            kept[address] = row
        return kept, columns, [queue, named]


def _differences(python: Any, core: Any, was: tuple[Any, Any]) -> Iterator[str]:
    """How the rows of one step differ, but for the values that `stored_rows` declares."""
    from write_conformance.image import changed

    from evermatter import stored_rows

    twins = []
    for (rows, columns, _), before in zip((python, core), was, strict=True):
        # The rows of the step before were equal, so what differs now is this step's.
        moved = {address: before.get(address) for address in changed(before, rows)}
        twins.append(stored_rows.Twin(columns, rows, moved))
    verdict = stored_rows.Verdict()
    for address in sorted(python[0].keys() | core[0].keys(), key=repr):
        rule = stored_rows.DECLARED.get(stored_rows.normalised(*address, ""))
        if rule is None or rule.moves:  # the others are rows that only one of the writers has
            stored_rows.row_diffs(*twins, address, verdict)
    yield from map(str, verdict.diffs)
    assert not verdict.carried, "a value that differed in an earlier step"
    if python[2] != core[2]:
        yield f"the order of the queue, or the pages of the change journal: {python[2]} / {core[2]}"


@pytest.mark.parametrize("layout", LAYOUTS)
def test_a_move_of_the_core_leaves_the_rows_that_python_leaves(made: Path, layout: str) -> None:
    """A person would lose a page or find it twice, or its links, its history or its class would stay at the old path."""
    kept = [pickle.loads((made / layout / role).read_bytes()) for role in ("python", "core")]
    (python, _), (core, moved) = kept
    assert moved == Counter(core=len(SHAPES)), "each move is one that the core commits"
    assert [step for step, _ in python] == [step for step, _ in core] and len(python) == 2 * len(SHAPES) + 1
    was: tuple[Any, Any] = ({}, {})
    readers = Reader(), Reader()
    for (step, *seen) in ((step, ours, theirs) for (step, ours), (_, theirs) in zip(python, core, strict=True)):
        ours, theirs = (reader.read(step, each) for reader, each in zip(readers, seen, strict=True))
        found = list(_differences(ours, theirs, was))
        assert not found, f"{layout} {step}:\n" + "\n".join(found[:40])
        was = (ours[0], theirs[0])


# --- What refuses a move, and what a dead process leaves ------------------------------------------------------------------


def _planned(private: Path, binary: str) -> Any:
    from test_save_commit_hostile import Planned

    from evermatter.collection_store import connection

    class Move(Planned):
        """A planned move on a store of its own."""

        def __init__(self) -> None:
            self.binary, self.private, self.token = binary, private, ""
            self.frame = json.loads((private / "plan.json").read_text(encoding="utf-8"))
            self.gate, self.journal = private / "gate.json", private / "journal"
            self.generation = private / "generation"
            self.store = private / connection.STORE_FILENAME
            self.log = Path(f"{self.store}-wal")
            self._forget_log()
            self.kept = self.store.read_bytes()
            self.kb = "Knowledge Base/" if any(
                write["page"].startswith("Knowledge Base/") for write in self.frame["save"]["writes"]) else ""
            (self.write,) = (write for write in self.frame["save"]["writes"] if write["kind"] == "moved")
            self.old, self.new = self.write["page"], self.write["to"]
            ((self.earlier,),) = self.sql("SELECT max(seq) FROM store_audit")

        def tables(self) -> dict[str, list[str]]:
            from evermatter.collection_store.native_operands import (
                FileRole,
                register_native_operands,
            )

            with closing(sqlite3.connect(self.store)) as store:
                # SQLite's check computes every index, and that of a collection's declared index calls this function.
                register_native_operands(store, databases={FileRole.STORE: "main"})
                assert store.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                assert store.execute("PRAGMA foreign_key_check").fetchall() == []
                names = store.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
                return {name: sorted(map(repr, store.execute(f'SELECT * FROM "{name}"')))  # noqa: S608
                        for (name,) in names.fetchall()}

        def places(self) -> list[str]:
            """Where the page stands, by the words that only it has."""
            words = "%Six hoops hold%" if "Barrel" in self.old else "%Fill the lantern%"
            return [path for (path,) in self.sql("SELECT path FROM store_pages WHERE CAST(body AS TEXT) LIKE ?", words)]

        def trail(self) -> list[tuple]:
            return self.sql("SELECT path, from_path FROM store_audit WHERE operation = 'move' AND seq > ? ORDER BY seq",
                            self.earlier)

    return Move()


@pytest.fixture(scope="module", params=LAYOUTS)
def moves(request: pytest.FixtureRequest, made: Path, save_binary: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    """The two planned moves of one layout. Each worker takes stores of its own."""
    from write_conformance import planned

    def own(name: str) -> Any:
        kept, private = made / request.param / "plans" / name, tmp_path_factory.mktemp(f"{request.param}-{name}") / "plan"
        shutil.copytree(kept, private)
        # The plan names its files, and the store by its place on the disk.
        text = (private / "plan.json").read_text(encoding="utf-8")
        frame = json.loads(text.replace(json.loads(text)["store"]["root"], str(private)))
        from evermatter import read_engine_client

        for each in (frame["store"], frame["grant"]["store"]):
            each["files"] = {file: read_engine_client.file_identity(private / file) for file in each["files"]}
        (private / "plan.json").write_text(json.dumps(frame, ensure_ascii=False), encoding="utf-8")
        return _planned(private, save_binary)

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(planned.BINARY, save_binary)
        yield {name: own(name) for name in PLANS}


LONG_AGO = "2020-01-01T00:00:00Z"
_PAGE = ("INSERT INTO store_pages(path, body, sha256, size, frontmatter_json, mtime_ns, revision) "
         "SELECT ?, body, sha256, size, frontmatter_json, mtime_ns, revision FROM store_pages WHERE path = ?")
_KEY = "INSERT INTO store_path_keys(path, path_key, name_key) VALUES (?, ?, ?)"
_LINK = ("INSERT INTO inbound_links(source_path, seq, line, context, raw_target, bucket_key) VALUES (?, 99, 1, '', ?, ?)")
_WAITS = "INSERT INTO store_derivation_queue(path, revision, operation, queued_at, failed_code) VALUES (?, 2, 'derive', ?, ?)"
_RENAME = "INSERT OR REPLACE INTO store_projection_queue(path, revision, operation, from_path, queued_at) VALUES (?, 1, 'move', ?, ?)"
_RETIRE = "INSERT INTO sensitivity_items(key, retired) VALUES (?, 1)"
#: What stands in the way of the rich move, and the refusal. `{old}`, `{new}` and `{kb}` are the plan's.
REFUSED: dict[str, tuple[list[tuple], str]] = {
    "a page stands at the new path": ([(_PAGE, "{new}", "{kb}Notes/Lantern oil.md")], "conflict"),
    "a file does": ([("INSERT INTO store_binaries(path, sha256, size, revision) VALUES (?, 'ab', 2, 1)", "{new}")], "conflict"),
    "the new path has an outside edit": (
        [("INSERT INTO store_held(path, kind, detected_at) VALUES (?, 'edit', ?)", "{new}", LONG_AGO)], "path_held"),
    "the old path has one": (
        [("INSERT INTO store_held(path, kind, detected_at) VALUES (?, 'edit', ?)", "{old}", LONG_AGO)], "path_held"),
    "a page differs from the new one by letter case": (
        [(_KEY, "{kb}Notes/Cooperage/BARREL hoops.md", "{key}notes/cooperage/barrel hoops.md", "barrel hoops")], "case_twin"),
    "a folder differs from the new one by letter case": (
        [(_KEY, "{kb}Notes/COOPERAGE/Staves.md", "{key}notes/cooperage/staves.md", "staves")], "case_twin"),
    "the page changed": ([("UPDATE store_pages SET revision = revision - 1 WHERE path = ?", "{old}")], "conflict"),
    "the page is gone from the store": ([("DELETE FROM store_pages WHERE path = ?", "{old}")], "conflict"),
    "the shared log is gone": ([("DELETE FROM store_pages WHERE path = ?", "{kb}log.md")], "conflict"),
    "a page now links to it by its path": (
        [(_LINK, "{kb}Notes/Lantern oil.md", "Notes/Barrel hoops", "Notes/Barrel hoops")], "conflict"),
    "a page now links to it by its name": ([(_LINK, "{kb}Notes/Lantern oil.md", "Barrel hoops", "Barrel hoops")], "conflict"),
    "the page waits for the index": ([(_WAITS, "{old}", LONG_AGO, None)], "dependents"),
    "the new path does": ([(_WAITS, "{new}", LONG_AGO, None)], "dependents"),
    "a page waits whose links nobody knows yet": ([(_WAITS, "{kb}Notes/Lantern oil.md", LONG_AGO, None)], "dependents"),
    "the page could not be read": ([(_WAITS, "{old}", LONG_AGO, "BROKEN")], "path_failed"),
    "the page came from a move whose file still waits": ([(_RENAME, "{old}", "{kb}Notes/Older name.md", LONG_AGO)], "move_pending"),
    "a move away from the new path waits": ([(_RENAME, "{kb}Notes/Older name.md", "{new}", LONG_AGO)], "move_pending"),
    "the new path is left from an earlier page with a class": ([(_RETIRE, "{new}")], "class_scope"),
    "the page has no item of its class": ([("DELETE FROM sensitivity_names WHERE item_id = (SELECT item_id FROM "
                                             "sensitivity_items WHERE key = ?)", "{old}"),
                                            ("DELETE FROM sensitivity_items WHERE key = ?", "{old}"),
                                            # The deletion takes the mark of the naming rule, which is refused elsewhere.
                                            ("INSERT OR REPLACE INTO store_meta(key, value) VALUES "
                                             "('sensitivity_name_rule', ?)", "[3, 3, null]")], "class_scope"),
    "the page has no custody": ([("DELETE FROM store_canonicity WHERE path = ?", "{old}")], "page_unported"),
    "the page is an original": (
        [("INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at) SELECT revision, path, operation, "
          "origin, sha256, 'preserve original Markdown', at FROM store_audit WHERE path = ?", "{old}")], "page_unported"),
    "the page has more parts": ([(
        "UPDATE store_pages SET frontmatter_json = json_set(frontmatter_json, '$.next_part', 'x') WHERE path = ?", "{old}")],
        "page_unported"),
    "a linking page has relations and no id": ([
        ("INSERT INTO store_unit_ids(id, parent_path, parent_ref, anchor) VALUES ('unit-bare', ?, NULL, 'bare')",
         "{kb}Notes/Cellar plan.md"),
        ("INSERT INTO store_relationships(id, source_unit_id, relation_type, target_page_path, created_revision) "
         "VALUES ('edge-bare', 'unit-bare', 'supports', ?, 1)", "{old}")], "page_unported"),
}


def _filled(move: Any, statements: list[tuple]) -> list[tuple]:
    def fill(value: Any) -> Any:
        return value.format(
            old=move.old, new=move.new, kb=move.kb, key=move.kb.casefold()) if isinstance(value, str) else value

    return [(sql, *map(fill, values)) for sql, *values in statements]


@pytest.mark.parametrize("case", REFUSED)
def test_a_move_that_the_store_does_not_allow_leaves_no_row(moves: dict[str, Any], case: str) -> None:
    """A person would lose the page that stands at the new path, an outside edit, or a link that nobody rewrote."""
    move, (statements, refusal) = moves[RICH], REFUSED[case]
    before = move.fresh(*_filled(move, statements))
    # The answer names no page: the one that links may be one that the caller must not see.
    assert move.save() == {"refused": refusal}
    assert move.tables() == before
    assert list(move.journal.iterdir()) == []


def _write(**changes: Any) -> Callable[[Any, dict[str, Any]], None]:
    def edit(_move: Any, frame: dict[str, Any]) -> None:
        next(write for write in frame["save"]["writes"] if write["kind"] == "moved").update(changes)

    return edit


def _beside(**write: Any) -> Callable[[Any, dict[str, Any]], None]:
    def edit(move: Any, frame: dict[str, Any]) -> None:
        filled = {name: value.format(old=move.old, new=move.new, kb=move.kb) if isinstance(value, str) else value
                  for name, value in write.items()}
        frame["save"]["writes"].append(filled)

    return edit


def _second(move: Any, frame: dict[str, Any]) -> None:
    ((revision, sha256),) = move.sql("SELECT revision, sha256 FROM store_pages WHERE path = ?", move.new.replace(
        "Cooperage/Barrel hoops", "Lantern oil"))
    frame["save"]["writes"].append({**move.write, "page": f"{move.kb}Notes/Lantern oil.md", "to": move.old,
                                    "base": [revision, sha256], "linked_from": None, "lineage": None})


PLANS_REFUSED: dict[str, tuple[Callable[[Any, dict[str, Any]], None], str]] = {
    "another page takes the old path": (_beside(kind="create", page="{old}", text="# Another\n"), "conflict"),
    "another page moves to the old path": (_second, "not_ported"),
    "another write is at the new path": (_beside(kind="create", page="{new}", text="# Another\n"), "conflict"),
    "the page moves to where it stands": (lambda move, frame: _write(to=move.old)(move, frame), "conflict"),
    "the page was read at another state": (lambda move, frame: _write(base=[1, "0" * 64])(move, frame), "conflict"),
    "it goes to the folder of the registries": (
        lambda move, frame: _write(to=f"{move.kb}_Schema/hoops.md")(move, frame), "policy_change"),
    "it becomes a file that is no page": (lambda move, frame: _write(to=f"{move.kb}Notes/hoops.txt")(move, frame), "not_ported"),
    "it becomes a page that every save shares": (
        lambda move, frame: _write(to=f"{move.kb}Notes/index.md")(move, frame), "not_ported"),
    "it becomes an entity": (
        lambda move, frame: _write(to=f"{frame['save']['entities']}Hoops.md")(move, frame), "page_unported"),
    "a link stands elsewhere than the plan says": (_write(links=[[0, "Barrel hoops"]]), "bytes_unkept"),
    "nobody knows where the new path is": (
        lambda move, frame: frame["save"]["inputs"]["places"]["paths"].pop(move.new), "unplaced"),
}


@pytest.mark.parametrize("case", PLANS_REFUSED)
def test_a_plan_that_is_no_single_move_leaves_no_row(moves: dict[str, Any], case: str) -> None:
    """A person would find a page at two places or at none, or text of it gone without an entry in its history."""
    move, (edit, refusal) = moves[RICH], PLANS_REFUSED[case]
    before = move.fresh()
    assert move.save(edit=lambda frame: edit(move, frame)) == {"refused": refusal}
    assert move.tables() == before


def test_a_name_that_another_page_has_too_is_no_link_to_the_page(moves: dict[str, Any]) -> None:
    """A person could not move one of two pages of one name, because a link by that name counted for both."""
    move = moves[RICH]
    move.fresh(("INSERT INTO inbound_sources(path, stem) VALUES (?, 'Barrel hoops')", f"{move.kb}Notes/Gear/Barrel hoops.md"),
               *_filled(move, REFUSED["a page now links to it by its name"][0]))
    assert "revision" in move.save()


@pytest.mark.parametrize("name", PLANS)
def test_a_process_that_dies_leaves_the_page_at_one_place(moves: dict[str, Any], name: str) -> None:
    """A person would find the page twice or not at all after a crash, or moved twice after the retry."""
    move = moves[name]
    for point in ("journal", "boundary", "before", "after", "pages", "whole"):
        before = move.fresh()
        token = _token()
        assert "died" in move.save(point, token=token), point
        assert move.tables() == before, point
        assert move.places() == [move.old], point
        assert "revision" in move.save(token=token), point
        assert (move.places(), move.trail()) == ([move.new], [(move.old, None), (move.new, move.old)]), point
    for point in ("committed", "advanced"):
        move.fresh()
        token = _token()
        assert "died" in move.save(point, token=token), point
        after = move.tables()
        assert (move.places(), move.trail()) == ([move.new], [(move.old, None), (move.new, move.old)]), point
        assert move.save(token=token) == {"refused": "token_used"}, point
        assert move.tables() == after, point


def _token() -> str:
    from evermatter import save_protocol

    return save_protocol.new_token()


def test_the_journal_and_the_outcome_say_where_the_page_was_and_is(moves: dict[str, Any]) -> None:
    """The service's caches would keep the old path, and the only copy of the old bytes would stand under a path that
    never held them."""
    move = moves[RICH]
    move.fresh()
    ((old,),) = move.sql("SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", move.old)
    made = move.save()
    (file,) = move.journal.iterdir()
    lines = [json.loads(line) for line in file.read_text(encoding="utf-8").split("\n") if line]
    kept = {line["path"]: line["body"] for line in lines if "path" in line}
    assert kept.keys() == {move.old, f"{move.kb}log.md"} and kept[move.old] == old
    result = json.loads(move.meta(f"core.result.{move.token}"))
    pages = result["intents"][-1]
    assert (sorted(pages["wrote"]), pages["created"], pages["moved"]) == (
        sorted([move.new, f"{move.kb}log.md"]), [], [[move.old, move.new]])
    assert result["revision"] == made["revision"]
    assert (move.meta("core.commits"), move.meta("core.revisions")) == ("1", "1")
    trail = move.sql("SELECT path, operation, from_path FROM store_audit WHERE revision = ? ORDER BY seq", made["revision"])
    assert trail == [(f"{move.kb}log.md", "write", None), (move.old, "move", None), (move.new, "move", move.old)]


def test_a_move_is_planned_again_in_the_turn_when_another_writer_came_first(moves: dict[str, Any]) -> None:
    """Each save of another client would stop every move, or a move would go past what that client had just saved."""
    move = moves[RICH]
    other = ("UPDATE store_mode SET revision = revision + 1",)

    def meanwhile(*statements: tuple) -> Callable[[], None]:
        def write() -> None:
            for statement in _filled(move, [other, *statements]):
                move.sql(*statement)

        return write

    move.fresh()
    ((revision,),) = move.sql("SELECT revision FROM store_mode")
    assert move.save("late", meanwhile())["revision"] == revision + 2
    assert (move.places(), move.trail()) == ([move.new], [(move.old, None), (move.new, move.old)])
    for case in ("a page stands at the new path", "the page changed", "a page now links to it by its path"):
        statements, refusal = REFUSED[case]
        move.fresh()
        assert move.save("late", meanwhile(*statements)) == {"refused": refusal}, case
        assert move.trail() == [], case
        assert move.old in move.places(), case


@pytest.mark.parametrize("name", PLANS)
def test_a_move_that_waited_behind_another_save_gives_its_turn_back(moves: dict[str, Any], name: str) -> None:
    """Catches a move onto a file that came after the service looked, and a refused one that leaves a row or a journal."""
    move = moves[name]
    move.gives_its_turn_back()
    assert move.trail() == [(move.old, None), (move.new, move.old)]  # once, after the second look


# --- Beside the running service ------------------------------------------------------------------------------------------


def beside(root: Path, old: str, new: str, token: str) -> None:
    """One move of the core in the vault that a service serves, under the vault's own boundary. Prints what it says."""
    import second_writer_process
    from read_conformance import environment

    environment.isolate(root)
    os.environ.update({**second_writer_process.LEASE, "EVERMATTER_VAULT_PATH": str(root / "vault"),
                       "EVERMATTER_WRITER_LEASE_URL": os.environ["SECOND_WRITER_COORDINATOR"]})
    from write_conformance import planned

    from evermatter import layout, mutation_lock, save_protocol, writer_lease
    from evermatter.collection_store import connection
    from evermatter.vault_store import write

    vault = root / "vault"
    layout.bind(vault)
    manager = writer_lease.get_manager()
    files = manager._mutation_coordinator_for(vault)
    boundary = save_protocol.Boundary(
        lock=files.lock_path, waiters=mutation_lock._waiters_lock_path(files.lock_path), holder=files.metadata_path,
        generation=writer_lease._commit_generation_path(manager.config.state_dir, vault),
    ).frame()
    private = root / f"core-{token}"
    private.mkdir(mode=0o700)
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        hand = Hand(root, "root", handle)
        change = write.StoreChange(write.Origin.GOVERNED, f"governed write: {OPERATION}",
                                   **hand.change(Shape(old, new, entry=True, logs=True), token))
        save = {"token": token, "command": "create_note", "point": "none"}
        frame = planned.frame(hand.store, handle.connection, planned.plan(vault, handle.connection, change), boundary, private, save=save)
    arguments, env = planned.command(frame, private, 1)
    os.execve(arguments[0], arguments, env)


@pytest.fixture
def services(template: Any) -> Iterator[tuple[Path, str, Any]]:  # noqa: F811
    from test_store_second_writer import arranged, serve

    with arranged(template) as (root, url):
        running = serve(root, url)
        try:
            yield root, url, running
        finally:
            running.child.kill()
            running.child.wait(60)


def test_a_page_that_the_core_moved_is_read_edited_found_and_moved_back(services: Any) -> None:
    """A person would open the page at its old place, or not find it, its earlier texts or its own edit after the move,
    because the service's caches did not learn of a move that another process made."""
    root, url, running = services

    def move(old: str, new: str) -> None:
        assert running.ask("settle")
        done = subprocess.run([sys.executable, __file__, "beside", str(root), old, new, _token()], check=False,
                              env={**os.environ, "SECOND_WRITER_COORDINATOR": url}, capture_output=True, text=True)
        assert '"revision"' in done.stdout, done.stdout[-2000:] + done.stderr[-4000:]
        assert running.ask("rows", "SELECT path FROM store_pages WHERE path IN (?, ?)", old, new) == [[new]]

    def said(tool: str, **arguments: Any) -> str:
        reply = running.ask("call", tool, arguments)
        assert not reply["error"], reply
        return json.dumps(reply["reply"], ensure_ascii=False)

    def observe(text: str) -> None:
        links = [{"relation": "supports", "page": "Lighthouse keeper roster"}]
        assert "after_hash" in said("add_observation", note="Harbor tide log", category="finding", text=text, links=links)

    old, new = "Insights/Harbor tide log.md", "Insights/Gear/Quay tide log.md"
    observe("Kelp was counted along the breakwater.")
    assert old in said("read_page", page="Harbor tide log"), "the service has the old path in its caches"
    move(old, new)
    page = said("read_page", page="Harbor tide log")
    assert new in page and "Kelp was counted" in page
    found = said("search_memory", query="kelp counted along the breakwater")
    hit = next(hit for hit in json.loads(found)["hits"] if hit["title"] == "Harbor tide log")
    # A reply has the path of a page only until the file of the page stands there. From then on its id names the page.
    where = hit["path"] if "path" in hit else said("read_page", page=hit["id"])
    assert new in where and f'"{old}"' not in found
    assert _kept(running, new) == 1, "the history from before the move"
    observe("Barnacles were counted on the pier.")
    assert _kept(running, new) == 2
    page = said("read_page", page="Harbor tide log")
    assert "Kelp was counted" in page and "Barnacles were counted" in page
    assert running.ask("settle")
    assert not (root / "vault" / old).exists() and "Barnacles" in (root / "vault" / new).read_text(encoding="utf-8")
    move(new, old)
    page = said("read_page", page="Harbor tide log")
    assert f'"{old}"' in page and "Barnacles were counted" in page
    assert _kept(running, old) == 2
    assert running.ask("settle")
    assert not (root / "vault" / new).exists() and "Barnacles" in (root / "vault" / old).read_text(encoding="utf-8")
    assert running.ask("rows", "SELECT path, from_path FROM store_audit WHERE operation = 'move' ORDER BY seq") == [
        [old, None], [new, old], [new, None], [old, new]]


def _kept(running: Any, page: str) -> int:
    """How many earlier texts the service finds for the page that stands at ``page``."""
    assert running.ask("settle"), "a history is withheld while the service looks up the names again, after every move"
    reply = running.ask("call", "inspect_memory", {
        "operation": "notes.read", "arguments": {"path": page, "history_limit": 50}})
    assert "revision_history" in reply["reply"], reply
    return len(reply["reply"]["revision_history"]["revisions"])


if __name__ == "__main__" and sys.argv[1] == "beside":
    beside(Path(sys.argv[2]), *sys.argv[3:])
elif __name__ == "__main__":
    twin(Path(sys.argv[1]), sys.argv[2], sys.argv[3], Path(sys.argv[4]))
else:
    from test_save_commit import coordinator_url, save_binary, template  # noqa: F401
