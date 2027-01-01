"""A page that goes to the bin and comes back: what the engine's transaction leaves is what Python's own commit leaves.

Python's own commands `delete_file` and `recover_from_trash` plan each change. In one twin of a vault Python commits it,
in the other one the engine's transaction does (`write_conformance.planned`), and after each step every row of the two
stores and every file of the two vaults is compared. The clock and the random ids of the two are the same.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_save_bin.py``. It builds the engine
with cargo, or uses what ``EVERMATTER_SAVE_TEST_BINARY`` and ``EVERMATTER_READ_ENGINE_BINARY`` name. Run as a program, the
file is the process of one twin.
"""

from __future__ import annotations

import dataclasses
import fcntl
import hashlib
import json
import os
import pickle
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, NamedTuple

import pytest

pytestmark = pytest.mark.timeout(1500)  # the first test of a layout waits for both twins
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / folder) for folder in ("src", "tests", "benchmarks", "native")]

import test_save_move as moving  # noqa: E402

LAYOUTS = moving.LAYOUTS
note = moving.note
#: A word that stands in one page alone.
RARE = "quillwort"
COMPOSED, DECOMPOSED = "Notes/K\u00fcbel list.md", "Notes/Pfla\u0308nzen list.md"
LANTERN, BARREL, FERN = "Notes/Lantern oil.md", "Notes/Barrel hoops.md", "Notes/Fern bed.md"
CARD = "Notes/Photo card.md"
TWINE, OTHER_TWINE, CORK = "Notes/Twine balls.md", "Notes/Gear/Twine balls.md", "Notes/Cork discs.md"

#: The pages of the proof, by their path inside the managed folder. `{kb}` is that folder with its slash.
PAGES = {
    **{path: moving.PAGES[path] for path in (
        LANTERN, BARREL, "Notes/Cellar plan.md", "Notes/Yard plan.md", "Notes/Shed plan.md", "Notes/Seed tray.md", COMPOSED, DECOMPOSED, "Notes/Tub plan.md",
        "Notes/Bellows.md", "Notes/Loan list.md", "Notes/Loan notes.md")},
    # No folder of compiled pages takes them, because a page comes back only as what its folder holds.
    **{f"Notes/Rope {name}.md": moving.PAGES[f"Insights/Rope {name}.md"] for name in ("splice", "care", "walk")},
    "Notes/Old mill.md": note("Old mill", "The wheel has twelve paddles.\n"),
    "Notes/Mill notes.md": note("Mill notes", "Counted at the mill.\n", 'derived_from: ["[[Old mill]]"]'),
    "Notes/Oar count.md": note("Oar count", "Eight oars.\n", "status: superseded", 'superseded_by: ["[[Oar tally]]"]'),
    "Notes/Oar tally.md": note("Oar tally", "Nine oars.\n", 'supersedes: ["[[Oar count]]"]'),
    FERN: note("Fern bed", f"The {RARE} grows beside the pond.\n", "planted: 2025-04-12", "tags: [shade, pond]",
               f"bed: {{rows: 3, soil: damp, keeper: {RARE}}}", "ratio: 0.5", "empty:"),
    TWINE: note("Twine balls", "Two balls of twine.\n"),
    OTHER_TWINE: note("Twine balls", "A ball in the gear box.\n"),
    CORK: note("Cork discs", "Cork from one tree.\n"),
}


class Step(NamedTuple):
    """What happens to one page in both twins: ``bin``, ``back`` or ``put``. `LATER` is the next second."""

    does: str
    page: str
    text: str = ""


LATER = Step("later", "")


def there_and_back(page: str) -> tuple[Step, ...]:
    return Step("bin", page), Step("back", page)


#: The steps of a shape, in one second but for `LATER`. Whatever is in the bin at its end stays there.
SHAPES: dict[str, tuple[Step, ...]] = {
    "without_links": there_and_back(LANTERN),
    "three_links_forced": there_and_back(BARREL),
    "units_and_relations": there_and_back("Notes/Rope splice.md"),
    "source_of_relations": there_and_back("Notes/Rope care.md"),
    "derived_from": there_and_back("Notes/Old mill.md"),
    "replaced_by_a_newer_page": there_and_back("Notes/Oar count.md"),
    "crlf_no_last_line_end": there_and_back("Notes/Seed tray.md"),
    "umlaut_composed": there_and_back(COMPOSED),
    "umlaut_decomposed": there_and_back(DECOMPOSED),
    "no_header": there_and_back("Notes/Bellows.md"),
    "date_list_and_mapping": there_and_back(FERN),
    "a_class_and_who_rests_on_it": there_and_back("Notes/Loan list.md"),
    "two_of_one_name_in_one_second": (Step("bin", TWINE), Step("bin", OTHER_TWINE), Step("back", OTHER_TWINE)),
    "a_new_page_at_the_place_goes_too": (
        Step("bin", CORK), Step("put", CORK, note("Cork discs", "Cork from a second tree.\n")), Step("bin", CORK), Step("back", CORK)),
    "edited_and_in_the_bin_again": (
        Step("put", LANTERN, note("Lantern oil", "Fill the lantern at noon.\n")), Step("bin", LANTERN), Step("back", LANTERN),
        # In the same second Python would find its entry in the log already, and write the log as it stands.
        LATER, Step("bin", LANTERN)),
}
BINNED = sum(step.does == "bin" for steps in SHAPES.values() for step in steps)
BROUGHT_BACK = sum(step.does == "back" for steps in SHAPES.values() for step in steps)


# --- The process of one twin -------------------------------------------------------------------------------------------


class Bench(moving.Hand):
    """This process's hold on the vault, through the commands that a person's request runs."""

    def __init__(self, work: Path, layout: str, handle: Any) -> None:
        super().__init__(work, layout, handle)
        self.work = work
        #: Where each page is in the bin.
        self.bin: dict[str, str] = {}
        #: What commits a page's way to the bin or back in place of Python, given the change.
        self.commits: Callable[[Any], Any] | None = None

    def seed(self) -> None:
        """The pages of the proof, with the units of three pages in relations to each other."""
        from evermatter.vault_store import relationships, write

        self.commit("create_note", puts=tuple(
            write.PagePut(self.prefix + path, text.replace("{kb}", self.prefix).encode()) for path, text in PAGES.items()))
        ids = {"splice": moving.SECOND_ID, "care": moving.THIRD_ID, "walk": moving.FOURTH_ID}
        page = {name: f"{self.prefix}Notes/Rope {name}.md" for name in ids}
        units = [relationships.UnitIdentity(f"unit-{anchor}", page[name], anchor, f"exomem://memory/{ids[name]}")
                 for anchor, name in (("long", "splice"), ("short", "splice"), ("tar", "care"), ("walk", "walk"))]
        edge = relationships.Relationship
        self.commit("connect_memory", relationship_change=relationships.Change(
            actor="owner", identities=tuple(units), reason="An invented link.",
            added=(edge("edge-in", "unit-tar", "supports", "unit-long"), edge("edge-out", "unit-short", "supports", "unit-walk"),
                   edge("edge-page", "unit-walk", "supports", None, page["splice"], f"exomem://memory/{ids['splice']}")),
        ))

    def settle(self) -> None:
        """What the store thread and the projector do after a save, until nothing waits."""
        from evermatter.vault_store import projector

        assert projector.drain(self.vault, self.writer) == {}
        self.settle_classes()

    def settle_classes(self) -> None:
        """The part of the store thread, which no file waits for."""
        from evermatter.vault_store import sensitivity_lineage

        conn, digest = self.writer.connection, sensitivity_lineage.claim_rules(self.vault).digest()
        for _ in range(50):
            sensitivity_lineage.settle(self.vault, self.writer)
            # The same question that Python's commit asks before it says at once what a file leaves behind.
            if sensitivity_lineage._resolvable(conn, digest) and not conn.execute("SELECT 1 FROM sensitivity_owed").fetchone():
                return
        raise AssertionError(f"the classes do not settle: {sensitivity_lineage.unsettled(conn, digest)}")

    @contextmanager
    def commands(self) -> Iterator[None]:
        """Bind the store as its thread does, and let `commits` take the commit of a page that moves."""
        from evermatter.collection_store import preview
        from evermatter.governance.principal import library_scope
        from evermatter.vault_store import write

        python = write.commit

        def commit(writer: Any, change: Any, *, committed: Callable[[], None] | None = None, **options: Any) -> Any:
            # A command that no request started has no name in its change.
            change = dataclasses.replace(change, reason=f"governed write: {moving.OPERATION}")
            if self.commits is None or not change.moves:
                return python(writer, change, committed=committed, **options)
            assert not options
            made = self.commits(change)
            if committed is not None:
                committed()  # it tells the caller that the change stands, as after a commit of Python's own
            return made

        token = preview._BOUND.set((self.vault.resolve(), self.writer, False))
        write.commit = commit
        try:
            with library_scope():
                yield
        finally:
            write.commit = python
            preview._BOUND.reset(token)

    @contextmanager
    def file_away(self, change: Any) -> Iterator[None]:
        """The page's file is away while the rows are derived, as it is once the projector was the faster one. Python takes
        the page for one that its file still holds otherwise, and keeps a second item of its classes."""
        file, aside = self.vault / change.moves[0].src, self.work / "aside"
        file.rename(aside)
        try:
            yield
        finally:
            aside.rename(file)

    @contextmanager
    def side_file_there(self, change: Any) -> Iterator[None]:
        """The side file stands at its place while Python derives the rows, as it does for the service, which renames it
        before its store thread derives. Python learns from it alone which path the page had."""
        places = [(self.vault / move.src, self.vault / move.dst) for move in change.binary_moves]
        for source, place in places:
            place.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, place)
        try:
            yield
        finally:
            for _source, place in places:
                place.unlink()

    def to_bin(self, page: str) -> str:
        from evermatter import delete_file

        with self.commands():
            made = delete_file.delete_file(
                self.vault, path=self.prefix + page, confirm=True, force_orphan=True, force_superseded=True, allow_curated=True)
        self.bin[page] = made.trash_path
        return made.trash_path

    def back(self, page: str) -> str:
        from evermatter import recover_from_trash

        with self.commands():
            return recover_from_trash.recover_from_trash(
                self.vault, trash_path=self.bin.pop(page), allow_curated=True).restored_path

    def do(self, step: Step) -> None:
        from evermatter.vault_store import write

        if step.does == "put":
            self.commit("edit", puts=(write.PagePut(self.prefix + step.page, step.text.encode()),))
        else:
            (self.to_bin if step.does == "bin" else self.back)(step.page)

    def files(self) -> dict[str, bytes]:
        return {path.relative_to(self.vault).as_posix(): path.read_bytes()
                for path in self.vault.rglob("*") if path.is_file()}

    def holding(self, word: str) -> list[str]:
        """Every column of the store and every file of the vault that has ``word``."""
        found = [f"file {name}" for name, data in self.files().items() if word.encode() in data.lower()]
        conn = self.writer.connection
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            cursor = conn.execute(f'SELECT * FROM "{table}"')  # noqa: S608
            names = [column[0] for column in cursor.description]
            for row in cursor:
                for name, value in zip(names, row, strict=True):
                    data = value if isinstance(value, bytes) else str(value).encode()
                    if word.encode() in data.lower():
                        found.append(f"{table}.{name}")
        return sorted(set(found))


def engine(*arguments: Any, **options: Any) -> dict[str, Any]:
    """`_engine`, asked again when a busy machine let its time end, which leaves nothing."""
    for _ in range(4):
        said = _engine(*arguments, **options)
        if said.get("refused") != "deadline":
            break
    return said


def _engine(bench: Bench, private: Path, change: Any, *, point: str = "none", boundary: dict[str, str] | None = None,
           token: str | None = None, edit: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """What the engine says when it commits ``change`` as a plan."""
    from write_conformance import planned

    from evermatter import save_protocol

    conn = bench.writer.connection
    plan = planned.plan(bench.vault, conn, change)
    boundary = boundary or {name: str(private / name) for name in ("lock", "waiters", "holder", "generation")}
    save = {"token": token or save_protocol.new_token(), "command": "create_note", "point": point, "turn_ns": time.time_ns()}
    frame = planned.frame(bench.store, conn, plan, boundary, private, save=save)
    if edit is not None:
        edit(frame)
    reader, answers = os.pipe()
    arguments, env = planned.command(frame, private, answers)
    done = subprocess.run(arguments, env=env, pass_fds=[answers], capture_output=True, text=True, check=False)
    os.close(answers)
    with os.fdopen(reader) as said:
        return json.loads(said.readline() or json.dumps({"died": done.returncode, "said": done.stderr[-2000:]}))


class Steps:
    """The steps of one twin, each in a file of its own. A step is every row of the store and every file of the vault, and a
    twin has a hundred of them: no process holds more than the few that it compares."""

    def __init__(self, folder: Path, names: list[str]) -> None:
        self.folder, self.names = folder, names

    def keep(self, name: str, rows: Any, files: dict[str, bytes]) -> None:
        with (self.folder / str(len(self.names))).open("xb") as file:
            pickle.dump((rows, files), file)
        self.names.append(name)

    def read(self, number: int) -> tuple[Any, dict[str, bytes]]:
        with (self.folder / str(number)).open("rb") as file:
            return pickle.load(file)


def twin(work: Path, layout: str, role: str, out: Path) -> None:
    """Run every shape and keep the rows and the files after each step."""
    from write_conformance.sources import Sources

    with Sources(first=1000) as sources, _opened(work, layout) as bench:
        from write_conformance import planned

        from evermatter.vault_store import relationships, write

        out.mkdir()
        steps = Steps(out, [])
        made: Counter[str] = Counter()
        words: list[tuple[str, list[str]]] = []
        at = ""

        def look(step: str) -> None:
            steps.keep(step, bench.rows(), bench.files())

        bench.seed()
        bench.settle()
        look("the pages")
        # Python derives a move in a second commit and gives its revision to the files of the relations. The core has
        # one revision for both, so Python's twin takes that of the move here.
        reproject = relationships.reproject_moved
        relationships.reproject_moved = lambda tx, paths, *, revision, at: reproject(tx, paths, revision=revision - 1, at=at)
        core, python = planned.Transaction(), write.commit

        def commits(change: Any) -> Any:
            plan = planned.plan(bench.vault, bench.writer.connection, change) if role == "core" else None
            with bench.file_away(change):
                if plan:
                    done = core._commit(bench.vault, bench.writer, plan)
                else:
                    with bench.side_file_there(change):
                        done = python(bench.writer, change)
                steps.keep(f"{at}, committed", bench.rows(), {})
            made["bin" if change.binary_moves else "back"] += 1
            return done

        bench.commits = commits
        for name, shape in SHAPES.items():
            sources.step(name)
            for number, step in enumerate(shape):
                if step is LATER:
                    sources.step(f"{name} later")
                    continue
                at = f"{name} {number} {step.does}"
                try:
                    bench.do(step)
                except Exception as error:
                    error.add_note(at)
                    raise
                look(f"{at}, answered")
                if step.page == FERN:
                    words.append((at, bench.holding(RARE)))
                bench.settle()
                look(f"{at}, its files")
        kept = [path.read_text(encoding="utf-8") for path in (core.private / "journal").rglob("*") if path.is_file()] \
            if role == "core" else []
        (out / "rest").write_bytes(pickle.dumps((steps.names, made, words, kept)))


@contextmanager
def _opened(work: Path, layout: str) -> Iterator[Bench]:
    from write_conformance import child

    child._set_up(work, None, resident=False)
    os.environ["EVERMATTER_VAULT_PATH"] = str(work / "vault")
    from evermatter import layout as layouts
    from evermatter.collection_store import connection

    layouts.bind(work / "vault")
    connection.wal_reset_fixed = lambda *_version: True  # the two processes write in turn
    with connection.open_writer(connection.store_path(work / "vault"), lease_check=lambda: True) as handle:
        yield Bench(work, layout, handle)



# --- The plans that the refusals and the ends of the engine take ---------------------------------------------------------

#: Each way of one page with three linking pages, as Python's own command plans it.
WAYS = ("bin", "back")
#: What a plan has no form for, by the way it changes and by what `planned` says of it.
UNPLANNED: dict[str, tuple[str, str]] = {
    "a page under a policy": ("bin", "a page under a policy goes to the bin or comes back"),
    "a page under a policy that comes back": ("back", "a page under a policy goes to the bin or comes back"),
    "a delete that leaves nothing in the bin": ("bin", "the change has deletes"),
    "a folder": ("bin", "the change has vacated_folders"),
    "two pages at once": ("bin", "several pages go to the bin or come back at once"),
    "a move inside the bin": ("bin", "a page moves inside the bin"),
    "a history entry": ("bin", "a history entry goes to the bin or comes back"),
    "another text on the way to the bin": ("bin", "a page changes on its way to the bin or back"),
    "another text on the way back": ("back", "a page changes on its way to the bin or back"),
    "no side file": ("bin", "a page goes to the bin or comes back without its side file alone"),
    "no side file on the way back": ("back", "a page goes to the bin or comes back without its side file alone"),
    "the side file of another page": ("bin", "a page goes to the bin or comes back without its side file alone"),
    "a file that is no side file": ("back", "a page goes to the bin or comes back without its side file alone"),
    "a file and no page": ("bin", "the change has a file that is no page"),
    "a page that is bound to a file": ("bin", "a page that is bound to a file"),
    "a page with parts": ("bin", "a page with parts"),
    "a page beside the store": ("bin", "the change is refused"),
    "a file at the place in the bin": ("bin", "a file stands at the new place"),
    "a file at the side file's place": ("bin", "a file stands at the new place"),
    "a file at the place to come back to": ("back", "a file stands at the new place"),
    "a file there in other letters": ("back", "a file stands at the new place"),
    "a file there in another Unicode form": ("back", "a file stands at the new place"),
    "the temporary is gone": ("bin", "the side file is missing or is no text"),
    "the side file is gone": ("back", "the side file is missing or is no text"),
    "the side file is no text": ("back", "the side file is missing or is no text"),
    "another place to come back to": ("back", "a page comes back to another place than its own"),
}


def _unplanned(bench: Bench, change: Any, case: str) -> str:
    """What `planned` says of ``change`` once ``case`` has changed it, or something on the disk."""
    from write_conformance import planned

    from evermatter import compiled_history, extraction_parts
    from evermatter.vault_store import derivation, write

    (move,) = change.moves
    new, conn, vault = dataclasses.replace, bench.writer.connection, bench.vault
    side = move.dst + ".meta.json" if change.binary_moves else move.src + ".meta.json"

    def of(**fields: Any) -> Any:
        return new(change, **fields)

    def said(made: Any = change) -> str:
        try:
            planned.plan(vault, conn, made)
        except planned.Unplanned as reason:
            return str(reason)
        return "planned"

    @contextmanager
    def file(path: str, data: bytes | None = b"another file") -> Iterator[None]:
        """Something else at ``path`` for a moment, or nothing."""
        place = vault / path
        place.parent.mkdir(parents=True, exist_ok=True)
        aside = place.with_name("aside")
        if was := place.exists():
            place.rename(aside)
        if data is not None:
            place.write_bytes(data)
        try:
            yield
        finally:
            place.unlink(missing_ok=True)
            if was:
                aside.rename(place)

    other = f"{bench.prefix}Notes/Lantern oil.md"
    match case:
        case "a page under a policy" | "a page under a policy that comes back":
            with derivation.own_rows():
                return said()
        case "a delete that leaves nothing in the bin":
            return said(of(moves=(), binary_moves=(), deletes=(write.PageDelete(move.src),)))
        case "a folder":
            return said(of(vacated_folders=(f"{bench.prefix}Notes",)))
        case "two pages at once":
            return said(of(moves=(move, write.PageMove(other, move.dst.replace("Barrel", "Lantern")))))
        case "a move inside the bin":
            return said(of(moves=(new(move, src=move.dst.replace("Barrel", "Older")),), expect={}))
        case "a history entry":
            return said(of(moves=(new(move, src=f"{compiled_history.history_root()}/ab/1.json"),), expect={}))
        case "another text on the way to the bin" | "another text on the way back":
            return said(of(moves=(new(move, body=b"# Another"),)))
        case "no side file" | "no side file on the way back":
            return said(of(binary_moves=(), binary_deletes=()))
        case "the side file of another page":
            return said(of(binary_moves=(new(change.binary_moves[0], dst=side.replace("Barrel", "Other")),)))
        case "a file that is no side file":
            return said(of(binary_deletes=(write.BinaryDelete(f"{bench.prefix}Notes/chart.bin"),)))
        case "a file and no page":
            return said(of(moves=(), expect={}))
        case "a page that is bound to a file":
            return said(of(moves=(new(move, src=f"{bench.prefix}{CARD}"),), expect={}))
        case "a page with parts":
            parts = vault / extraction_parts.folder_for(Path(move.src))
            parts.mkdir()
            try:
                return said()
            finally:
                parts.rmdir()
        case "a page beside the store":
            return said(of(moves=(new(move, src=f"{bench.prefix}Notes/Nobody.md"),), expect={}))
        case "a file at the place in the bin" | "a file at the place to come back to":
            with file(move.dst):
                return said()
        case "a file at the side file's place":
            with file(side):
                return said()
        case "a file there in other letters":
            with file(move.dst.replace("Barrel", "BARREL")):
                return said()
        case "a file there in another Unicode form":
            placed = [new(move, dst=f"{bench.prefix}Notes/K\u00fcbel.md")]
            with file(f"{bench.prefix}Notes/Ku\u0308bel.md"):
                return said(of(moves=tuple(placed), expect={}))
        case "the temporary is gone":
            with file(change.binary_moves[0].src, None):
                return said()
        case "the side file is gone":
            with file(side, None):
                return said()
        case "the side file is no text":
            with file(side, b"\xff\xfe"):
                return said()
        case "another place to come back to":
            return said(of(moves=(new(move, dst=f"{bench.prefix}Notes/Barrel hoops (2).md"),), expect={}))
    raise AssertionError(case)


def plans(work: Path, layout: str, out: Path) -> None:
    """Keep each way of one page as a plan beside a copy of the store, for the engine to commit there as often as a test
    asks, and what `planned` says of each change that it does not take."""
    from write_conformance.sources import Sources

    with Sources(first=1000), _opened(work, layout) as bench:
        from write_conformance import planned

        from evermatter.vault_store import write

        out.mkdir()
        bench.seed()
        bench.commit("create_note", puts=(write.PagePut(
            bench.prefix + CARD, note("Photo card", "A card.\n", "evidence_file: Notes/photo.jpg").encode()),))
        bench.settle()
        python, said = write.commit, {}

        def commits(change: Any) -> Any:
            way = "bin" if change.binary_moves else "back"
            _keep(bench, planned.plan(bench.vault, bench.writer.connection, change), out / way)
            said.update({case: _unplanned(bench, change, case) for case, (its, _) in UNPLANNED.items() if its == way})
            with bench.file_away(change):
                return python(bench.writer, change)

        bench.commits = commits
        bench.to_bin(BARREL)
        bench.settle()
        bench.back(BARREL)
        (out / "unplanned.json").write_text(json.dumps(said), encoding="utf-8")


def _keep(bench: Bench, made: dict[str, Any], private: Path) -> None:
    from write_conformance import planned

    private.mkdir(mode=0o700)
    store = private / bench.store.name
    with closing(sqlite3.connect(store)) as copy:
        bench.writer.connection.backup(copy)
        copy.execute("PRAGMA journal_mode = WAL")
    boundary = {each: str(private / each) for each in ("lock", "waiters", "holder", "generation")}
    save = {"token": "", "command": "create_note", "point": "none", "again": True}
    frame = planned.frame(store, bench.writer.connection, made, boundary, private, save=save)
    (private / "plan.json").write_text(json.dumps(frame, ensure_ascii=False), encoding="utf-8")


# --- A process that dies, and a disk that refuses ------------------------------------------------------------------------

#: The points of the engine's transaction before its commit, and after it.
BEFORE, AFTER = ("journal", "boundary", "before", "after", "pages", "whole"), ("committed", "advanced")
#: The points of the worker around the engine's commit: the temporary is written, the commit has returned and no file is
#: renamed, and the side file is renamed while the store still says that it waits.
ENDS = {"bin": {**dict.fromkeys(("placed", *BEFORE), False), **dict.fromkeys((*AFTER, "answered", "renamed"), True)},
        "back": {**dict.fromkeys(BEFORE, False), **dict.fromkeys((*AFTER, "answered"), True)}}


def _ending(way: str, point: str) -> str:
    return f"Notes/{way} {point}.md"


def ends(work: Path, layout: str, out: Path) -> None:
    """Let a process die at each point of each way, each with a page of its own, then start afresh and ask again."""
    from evermatter import delete_file, recover_from_trash  # noqa: F401 - each child has them then
    from evermatter.vault_store import importer, projector, write  # noqa: F401

    cases = [(way, point) for way, points in ENDS.items() for point in points]
    texts = {_ending(way, point): note(f"{way} {point}", f"The {way}-{point} page.\n") for way, point in cases}
    slots = work / "slots.json"

    def alone(does: Callable[[Bench], Any]) -> int:
        """Run ``does`` in a process of its own, with a hold of its own on the vault. Gives its exit code."""
        if child := os.fork():
            return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
        code = 1
        try:
            with _opened(work, layout) as bench:
                if slots.exists():
                    bench.bin = json.loads(slots.read_text(encoding="utf-8"))
                does(bench)
            code = 0
        except BaseException:  # noqa: BLE001 - the parent reads the code, and the trace stands in its log
            import traceback

            traceback.print_exc()
        finally:
            sys.stderr.flush()
            os._exit(code)

    def first(bench: Bench) -> None:
        bench.seed()
        bench.commit("create_note", puts=tuple(
            write.PagePut(bench.prefix + path, text.encode()) for path, text in texts.items()))
        bench.settle()
        bench.commits = lambda change: _landed(engine(bench, _private(work, "back", "first"), change), change)
        for way, point in cases:
            if way == "back":
                bench.to_bin(_ending(way, point))
                bench.settle()
        slots.write_text(json.dumps(bench.bin), encoding="utf-8")

    def dying(way: str, point: str) -> Callable[[Bench], None]:
        from evermatter import reserved_paths

        def die_after(name: str) -> None:
            real = getattr(reserved_paths, name)

            def ended(*arguments: Any, **options: Any) -> None:
                real(*arguments, **options)
                os._exit(9)

            setattr(reserved_paths, name, ended)

        def run(bench: Bench) -> None:
            def commits(change: Any) -> Any:
                said = engine(bench, _private(work, way, point), change, point=point if point in (*BEFORE, *AFTER) else "none")
                assert ("died" in said) == (point in (*BEFORE, *AFTER)), said
                if point == "renamed":
                    return _landed(said, change)
                os._exit(9)

            bench.settle_classes()  # of the case before, whose files stay as its process left them
            bench.commits = commits
            if point == "placed":
                die_after("publish_generic_bytes")
            if point == "renamed":
                die_after("move_generic_path")
            (bench.to_bin if way == "bin" else bench.back)(_ending(way, point))

        return run

    found: dict[str, Any] = {}

    def afresh(bench: Bench) -> None:
        import test_vault_store_lifecycle_kills as kills

        def seen() -> dict[str, Any]:
            pages = dict(bench.writer.connection.execute("SELECT path, CAST(body AS TEXT) FROM store_pages").fetchall())
            records = [path for (path,) in bench.writer.connection.execute("SELECT path FROM store_binaries")]
            files = bench.files()
            return {_ending(way, point): {
                "pages": [path for path, body in pages.items() if f"The {way}-{point} page." in body],
                "files": [path for path, body in files.items() if f"The {way}-{point} page.".encode() in body],
                "sides": sorted(path for path in files if f"{way} {point}.md.meta.json" in path),
                "records": sorted(path for path in records if f"{way} {point}.md.meta.json" in path),
            } for way, point in cases}

        def others() -> dict[str, str]:
            return {path: hashlib.sha256(data).hexdigest() for path, data in bench.files().items()
                    if not any(f"{way} {point}.md" in path for way, point in cases) and not path.endswith("log.md")
                    and ".exomem-pending-" not in path}

        before = json.loads((work / "others.json").read_text(encoding="utf-8")) if (work / "others.json").exists() else None
        if before is None:
            (work / "others.json").write_text(json.dumps(others()), encoding="utf-8")
            return
        kills.settle(bench.vault, bench.writer)
        found["started"], found["others"] = seen(), others() == before
        bench.settle()
        found["again"] = {}
        for way, point in cases:
            bench.commits = lambda change, way=way, point=point: _landed(
                engine(bench, _private(work, way, point), change), change)
            try:
                (bench.to_bin if way == "bin" else bench.back)(_ending(way, point))
                found["again"][_ending(way, point)] = "done"
            except (delete_file.DeleteFileError, recover_from_trash.RecoverError) as error:
                found["again"][_ending(way, point)] = error.code
            bench.settle()
        found["asked"], found["others"] = seen(), found["others"] and others() == before
        out.write_text(json.dumps(found), encoding="utf-8")

    assert alone(first) == 0
    assert alone(afresh) == 0
    for way, point in cases:
        assert alone(dying(way, point)) == 9, (way, point)
    assert alone(afresh) == 0


def _private(work: Path, way: str, point: str) -> Path:
    private = work / f"core {way} {point}"
    private.mkdir(mode=0o700, exist_ok=True)
    return private


def _landed(said: dict[str, Any], change: Any) -> Any:
    """Python's result of a commit that the engine made, or Python's end of one that it refused."""
    from write_conformance import planned

    from evermatter.vault_store import write

    if "refused" in said:
        raise planned.Unplanned(said["refused"])
    return write.CommitResult(said["revision"], tuple(move.dst for move in change.moves), tuple(m.src for m in change.moves))


def hands(work: Path, layout: str, out: Path) -> None:
    """What the worker does around the engine: it takes the temporary away after a refusal, and a side file that it cannot
    rename stays for the projector."""
    with _opened(work, layout) as bench:
        from write_conformance import planned

        from evermatter import reserved_paths

        found: dict[str, Any] = {}
        private = _private(work, "hands", "of the worker")
        bench.seed()
        bench.settle()

        def stale(frame: dict[str, Any]) -> None:
            next(write for write in frame["save"]["writes"] if write["kind"] == "moved")["base"] = [1, "0" * 64]

        def refused(way: Callable[[str], Any]) -> list[Any]:
            before, files, kept = bench.rows()[0], bench.files(), dict(bench.bin)
            bench.commits = lambda change: _landed(engine(bench, private, change, edit=stale), change)
            try:
                way(BARREL)
            except planned.Unplanned as reason:
                bench.bin = kept
                return [str(reason), bench.rows()[0] == before, bench.files() == files]
            return ["done"]

        found["bin refused"] = refused(bench.to_bin)
        bench.commits = lambda change: _landed(engine(bench, private, change), change)
        rename = reserved_paths.move_generic_path

        def failing(*_arguments: Any, **_options: Any) -> None:
            raise OSError("the disk refuses")

        reserved_paths.move_generic_path = failing
        from evermatter import delete_file

        with bench.commands():
            made = delete_file.delete_file(bench.vault, path=bench.prefix + BARREL, confirm=True, force_orphan=True)
        reserved_paths.move_generic_path = rename
        bench.bin[BARREL] = made.trash_path
        side = bench.vault / made.trash_meta_path
        found["left"] = [any(made.trash_meta_path in warning for warning in made.warnings), side.exists(), bench.writer.connection.execute(
            "SELECT operation FROM store_projection_queue WHERE path = ?", (made.trash_meta_path,)).fetchall()]
        bench.settle()
        found["finished"] = [side.exists(), json.loads(side.read_text(encoding="utf-8"))["original_path"] == bench.prefix + BARREL,
                             [path for path in bench.files() if ".exomem-pending-" in path]]
        found["back refused"] = refused(bench.back)
        out.write_text(json.dumps(found), encoding="utf-8")


# --- What the tests look at ----------------------------------------------------------------------------------------------

#: The processes that take turns at the path of one built vault.
TURNS = (("python", "core"), ("plans", "hands", "ends"))


def _turn(place: Path, layout: str, roles: tuple[str, ...]) -> None:
    """The product names a vault's state after its path, so each process works on a copy at the path of the build."""
    run = place / f"work-{roles[0]}" / "run"
    run.parent.mkdir()
    moving.ran(["-m", "write_conformance", "child", "--work", str(run), "--build", "open", "--layout", layout])
    run.rename(run.with_name("kept"))
    for role in roles:
        shutil.copytree(run.with_name("kept"), run, symlinks=True)
        moving.ran([__file__, str(run), layout, role, str(place / role)])
        run.rename(run.with_name(f"{role}-ran"))


@pytest.fixture(scope="session")
def made(tmp_path_factory: pytest.TempPathFactory, save_binary: str) -> Path:
    """One folder per layout, made once for all processes of a test run."""
    shared = tmp_path_factory.getbasetemp()
    if "PYTEST_XDIST_WORKER" in os.environ:
        shared = shared.parent
    place = shared / "bins"
    with (shared / "bins.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # One failure is that of every test, and no reason to build all of it again for each.
        failed = shared / "bins.failed"
        assert not failed.exists(), failed.read_text(encoding="utf-8")
        if not place.exists():
            failed.write_text("the processes of the twins did not end well: see the first test", encoding="utf-8")
            with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(max(2, (os.cpu_count() or 2) // 2)) as pool:
                patch.setenv("EVERMATTER_SAVE_TEST_BINARY", save_binary)
                parts = Path(tempfile.mkdtemp(prefix="bins-", dir=shared))
                for layout in LAYOUTS:
                    (parts / layout).mkdir()
                jobs = [pool.submit(_turn, parts / layout, layout, roles) for roles in TURNS for layout in LAYOUTS]
                for job in jobs:
                    job.result()
            parts.rename(place)
            failed.unlink()
    return place


def _left(made: Path, layout: str, role: str) -> tuple[Steps, Counter[str], list[tuple[str, list[str]]], list[str]]:
    """The steps of a twin, its commits by their way, where `RARE` stood, and the text of the engine's journal."""
    folder = made / layout / role
    names, commits, words, journal = pickle.loads((folder / "rest").read_bytes())
    return Steps(folder, names), commits, words, journal


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_bin_of_the_core_leaves_the_rows_and_files_that_python_leaves(made: Path, layout: str) -> None:
    """A person would lose a page, find it twice, or have an entry in the bin that nobody can bring back."""
    (python, by_python, _, _), (core, by_core, _, _) = (_left(made, layout, role) for role in ("python", "core"))
    assert by_core == by_python == Counter(bin=BINNED, back=BROUGHT_BACK) and BINNED > 0 and BROUGHT_BACK > 0
    assert python.names == core.names
    assert sum(name.endswith("committed") for name in python.names) == BINNED + BROUGHT_BACK
    was: tuple[Any, Any] = ({}, {})
    readers = moving.Reader(), moving.Reader()
    for number, step in enumerate(python.names):
        (rows, files), (its_rows, its_files) = python.read(number), core.read(number)
        ours, theirs = (reader.read(step, each) for reader, each in zip(readers, (rows, its_rows), strict=True))
        found = list(moving._differences(ours, theirs, was))
        assert not found, f"{layout} {step}:\n" + "\n".join(found[:40])
        assert files == its_files, f"{layout} {step}"
        was = (ours[0], theirs[0])


def _of(rows: dict[Any, tuple], columns: Any, table: str, path: str, *without: str) -> list[dict[str, Any]]:
    names = columns["store", table]
    return [{name: value for name, value in zip(names, row, strict=True) if name not in without}
            for address, row in rows.items() if address.table == table and path in row]


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("name", [name for name, steps in SHAPES.items() if steps == there_and_back(steps[0].page)])
def test_a_page_that_came_back_is_what_it_was(made: Path, layout: str, name: str) -> None:
    """A person would get back a page with another time, id or origin, or without its earlier texts."""
    core = _left(made, layout, "core")[0]
    prefix = "Knowledge Base/" if layout == "nested" else ""
    page, back = prefix + SHAPES[name][0].page, core.read(core.names.index(f"{name} 1 back, its files"))
    before = core.read(core.names.index(f"{name} 0 bin, committed") - 1)
    for table in ("store_pages", "store_canonicity"):
        was, now = (_of(seen[0][0], seen[0][1], table, page, "revision") for seen in (before, back))
        assert was == now and len(was) == 1, table
    assert before[1][page] == back[1][page]
    trail = [(row["operation"], row["from_path"] is not None) for row in _of(*back[0][:2], "store_audit", page)]
    # Out of the bin and into it, each as the path that is left and the one that is taken.
    assert Counter(trail)["move", True] == 2 and Counter(trail)["move", False] == 1


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_text_of_a_page_stands_only_where_python_puts_it(made: Path, layout: str) -> None:
    """A person who empties the bin would leave the words of the page in a place that nobody knows of."""
    (_, _, python, _), (_, _, core, journal) = (_left(made, layout, role) for role in ("python", "core"))
    assert python == core and [step for step, _ in core] == ["date_list_and_mapping 0 bin", "date_list_and_mapping 1 back"]
    for _, places in core:
        # The full-text blocks keep the words of a row that is gone until SQLite merges them, after every save.
        assert {place for place in places if not place.startswith("file ")} <= {
            "store_pages.body", "store_pages.frontmatter_json", "fts_data.block", "fts.stemmed", "fts_content.c0",
            "pages.ranking_json", "tri.body_lower", "tri_content.c1", "tri_data.block"}
        assert any(place.startswith("file ") for place in places)
    lines = [json.loads(line) for text in journal for line in text.split("\n") if line.strip()]
    holding = [line for line in lines if RARE in json.dumps(line).lower()]
    # The old bytes of the page, once for each way, as for every save.
    assert all(line["path"].endswith("Fern bed.md") and "original_path" not in line["body"] for line in holding)
    assert len(holding) <= 2


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("case", UNPLANNED)
def test_a_change_that_no_plan_can_say_names_what_it_is(made: Path, layout: str, case: str) -> None:
    """A person's page would go to the bin without what goes with it, or over a file that the store does not know."""
    said = json.loads((made / layout / "plans" / "unplanned.json").read_text(encoding="utf-8"))
    assert said[case] == UNPLANNED[case][1]


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_worker_leaves_nothing_of_a_refused_save_and_finishes_a_late_rename(made: Path, layout: str) -> None:
    """A person would find a stray file after a refusal, or an entry in the bin without its side file."""
    assert json.loads((made / layout / "hands").read_text(encoding="utf-8")) == {
        "bin refused": ["conflict", True, True], "left": [True, False, [["move"]]], "finished": [True, True, []],
        "back refused": ["conflict", True, True]}


@pytest.mark.parametrize("layout", LAYOUTS)
def test_a_process_that_dies_leaves_the_page_in_one_place_with_its_side_file(made: Path, layout: str) -> None:
    """A person would find the page twice or not at all after a crash, or two entries in the bin after the retry."""
    found = json.loads((made / layout / "ends").read_text(encoding="utf-8"))
    assert found["others"], "another file of the vault changed"
    assert found["again"].keys() == {_ending(way, point) for way, points in ENDS.items() for point in points}
    for way, points in ENDS.items():
        for point, is_saved in points.items():
            name = _ending(way, point)
            for moment, is_done in (("started", is_saved), ("asked", True)):
                seen = found[moment][name]
                in_bin = is_done == (way == "bin")
                assert len(seen["pages"]) == 1 and seen["pages"] == seen["files"], (name, moment)
                assert ("_trash/" in seen["pages"][0]) == in_bin, (name, moment)
                assert seen["sides"] == seen["records"] == [seen["pages"][0] + ".meta.json"] * in_bin, (name, moment)
            assert found["again"][name] == ("NOT_FOUND" if is_saved else "done"), name


# --- What refuses, and what a dead engine leaves -------------------------------------------------------------------------


@pytest.fixture(scope="module", params=LAYOUTS)
def ways(request: pytest.FixtureRequest, made: Path, save_binary: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    """The two planned ways of one page in one layout. Each worker takes stores of its own."""
    from write_conformance import planned

    from evermatter import read_engine_client

    def own(way: str) -> Any:
        kept, private = made / request.param / "plans" / way, tmp_path_factory.mktemp(f"{request.param}-{way}") / "plan"
        shutil.copytree(kept, private)
        text = (private / "plan.json").read_text(encoding="utf-8")
        frame = json.loads(text.replace(json.loads(text)["store"]["root"], str(private)))
        for each in (frame["store"], frame["grant"]["store"]):
            each["files"] = {file: read_engine_client.file_identity(private / file) for file in each["files"]}
        (private / "plan.json").write_text(json.dumps(frame, ensure_ascii=False), encoding="utf-8")
        plan = moving._planned(private, save_binary)
        plan.side = plan.write["side"]["page"]
        plan.names = {"old": plan.old, "new": plan.new, "kb": plan.kb, "key": plan.kb.casefold(), "side": plan.side,
                      "folder": plan.side.rpartition("/")[0], "temporary": plan.write["side"]["way"].get("placed", "")}
        return plan

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(planned.BINARY, save_binary)
        yield {way: own(way) for way in WAYS}


_HELD = "INSERT INTO store_held(path, kind, detected_at) VALUES (?, 'edit', ?)"
_FILE = "INSERT INTO store_binaries(path, sha256, size, revision) VALUES (?, 'ab', 2, 1)"
_OWED = "INSERT OR IGNORE INTO sensitivity_owed(key) VALUES (?)"
_SETS = "INSERT OR REPLACE INTO scope_set(scope_set_id, scope_ids) VALUES ('invented', '[\"a\"]')"
_RULED = "UPDATE page_scope_set SET state = 'resolved', scope_set_id = 'invented' WHERE path = ?"
_CLASS = ("INSERT INTO sensitivity_support(item_id, class, basis) SELECT item_id, 'legal', 'cited' FROM sensitivity_items "
          "WHERE key = ?")
#: What stands in the way in the store, by the way that it stops. The names in braces are those of the plan.
REFUSED: dict[str, tuple[str, list[tuple], str]] = {
    f"{way}: {case}": (way, *what) for way in WAYS for case, what in {
        "a page stands at the new place": ([(moving._PAGE, "{new}", "{kb}Notes/Lantern oil.md")], "conflict"),
        "a file does": ([(_FILE, "{new}")], "conflict"),
        "an outside edit of the new place": ([(_HELD, "{new}", moving.LONG_AGO)], "path_held"),
        "an outside edit of the old place": ([(_HELD, "{old}", moving.LONG_AGO)], "path_held"),
        "the page changed": ([("UPDATE store_pages SET revision = revision - 1 WHERE path = ?", "{old}")], "conflict"),
        "the page is beside the store": ([("DELETE FROM store_pages WHERE path = ?", "{old}")], "conflict"),
        "the page waits for the index": ([(moving._WAITS, "{old}", moving.LONG_AGO, None)], "dependents"),
        "the page could not be read": ([(moving._WAITS, "{old}", moving.LONG_AGO, "BROKEN")], "path_failed"),
        "the first move still waits": ([(moving._RENAME, "{old}", "{kb}Notes/Older name.md", moving.LONG_AGO)], "move_pending"),
        "the side file's rename still waits": (
            [(moving._RENAME, "{side}", "{folder}/.exomem-pending-older", moving.LONG_AGO)], "move_pending"),
        "the page is an original": ([(
            "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at) SELECT revision, path, 'write', "
            "'x', sha256, 'preserve original Markdown', 'x' FROM store_pages WHERE path = ?", "{old}")], "page_unported"),
        "the page has more parts": ([(
            "UPDATE store_pages SET frontmatter_json = json_set(frontmatter_json, '$.next_part', 'x') WHERE path = ?",
            "{old}")], "page_unported"),
        "the page is under a policy": ([(_SETS,), (_RULED, "{old}")], "governance"),
        "the classes do not rest": ([(_OWED, "{old}")], "lineage_owed"),
        "the store is still naming what has a class": (
            [("DELETE FROM store_meta WHERE key = 'sensitivity_name_rule'",)], "name_rule"),
        "the relations that carry a class are others": (
            [("UPDATE store_meta SET value = 'x' WHERE key = 'sensitivity_claim_rules'",)], "dependents"),
    }.items()} | {
    "bin: a file has the side file's place": ("bin", [(_FILE, "{side}")], "conflict"),
    "bin: a page has it": ("bin", [(moving._PAGE, "{side}", "{kb}Notes/Lantern oil.md")], "page_unported"),
    "bin: the store has recorded the temporary": ("bin", [(_FILE, "{temporary}")], "conflict"),
    "bin: a page now links to it": (
        "bin", [(moving._LINK, "{kb}Notes/Lantern oil.md", "Notes/Barrel hoops", "Notes/Barrel hoops")], "conflict"),
    "bin: the page is that of a file": ("bin", [(_FILE, "{kb}Notes/Barrel hoops")], "page_unported"),
    "bin: the day's folder stands in other letters": (
        "bin", [("DELETE FROM store_path_keys WHERE path LIKE '%_trash/%'",),
                (moving._KEY, "{kb}_TRASH/2026-03-10/x.md", "{key}_trash/2026-03-10/x.md", "x")], "case_twin"),
    "bin: the place in other letters": ("bin", [(moving._KEY, "{upper}", "{folded}", None)], "case_twin"),
    "bin: the side file's place in other letters": (
        "bin", [(moving._KEY, "{upper_side}", "{folded_side}", None)], "case_twin"),
    "back: the place in other letters": (
        "back", [(moving._KEY, "{kb}Notes/BARREL hoops.md", "{key}notes/barrel hoops.md", "barrel hoops")], "case_twin"),
    "back: the store has no side file": ("back", [("DELETE FROM store_binaries WHERE path = ?", "{side}"),
                                                    ("DELETE FROM sensitivity_owed",)], "side_file"),
    "back: the side file is another one now": (
        "back", [("UPDATE store_binaries SET revision = revision - 1 WHERE path = ?", "{side}")], "conflict"),
    "back: the side file has a class": ("back", [(_CLASS, "/binary/{side}")], "class_scope"),
}


def _filled(plan: Any, statements: list[tuple]) -> list[tuple]:
    from evermatter.vault_store import path_keys

    names = {**plan.names, "upper": plan.new.replace("Barrel", "BARREL"), "folded": path_keys.key(plan.new),
             "upper_side": plan.side.replace("Barrel", "BARREL"), "folded_side": path_keys.key(plan.side)}
    return [(sql, *(value.format(**names) if isinstance(value, str) else value for value in values))
            for sql, *values in statements]


@pytest.mark.parametrize("case", REFUSED)
def test_what_the_store_does_not_allow_leaves_no_row(ways: dict[str, Any], case: str) -> None:
    """A person would lose the page that stands at the place, or get an entry in the bin that nobody can bring back."""
    way, statements, refusal = REFUSED[case]
    plan = ways[way]
    before = plan.fresh(*_filled(plan, statements))
    # The answer names no page: the one that links may be one that the caller must not see.
    assert plan.save() == {"refused": refusal}
    assert plan.tables() == before
    assert list(plan.journal.iterdir()) == []


def _moved(**changes: Any) -> Callable[[Any, dict[str, Any]], None]:
    def edit(plan: Any, frame: dict[str, Any]) -> None:
        filled = {name: value.format(**plan.names) if isinstance(value, str) else value for name, value in changes.items()}
        next(write for write in frame["save"]["writes"] if write["kind"] == "moved").update(filled)

    return edit


def _side(change: Callable[[Any, dict[str, Any]], None]) -> Callable[[Any, dict[str, Any]], None]:
    def edit(plan: Any, frame: dict[str, Any]) -> None:
        change(plan, next(write for write in frame["save"]["writes"] if write["kind"] == "moved")["side"])

    return edit


def _said(**fields: Any) -> Callable[[Any, dict[str, Any]], None]:
    """Other fields in the side file."""
    return _side(lambda plan, side: side.update(text=json.dumps({**json.loads(side["text"]), **fields}, indent=2)))


def _beside(plan: Any, frame: dict[str, Any]) -> None:
    frame["save"]["writes"].append({"kind": "create", "page": plan.new, "text": "# Another\n"})


def _twice(plan: Any, frame: dict[str, Any]) -> None:
    ((revision, sha256),) = plan.sql("SELECT revision, sha256 FROM store_pages WHERE path = ?", f"{plan.kb}Notes/Lantern oil.md")
    frame["save"]["writes"].append({**plan.write, "page": f"{plan.kb}Notes/Lantern oil.md", "to": f"{plan.kb}Notes/Oil.md",
                                    "base": [revision, sha256], "side": None})


#: What a plan may not say, by its way.
PLANS_REFUSED: dict[str, tuple[str, Callable[[Any, dict[str, Any]], None], str]] = {
    "nobody asked who links to the page": ("bin", _moved(linked_from=None), "not_ported"),
    "the page's text changes": ("bin", _moved(lineage={"operation": "op-1"}), "not_ported"),
    "the page's text changes on the way back": ("back", _moved(lineage={"operation": "op-1"}), "not_ported"),
    "several pages": ("bin", _twice, "not_ported"),
    "another write is at the new place": ("bin", _beside, "conflict"),
    "the page goes to a place outside the bin": ("bin", _moved(to="{kb}Notes/Gear/Barrel hoops.md"), "side_file"),
    "the page comes back into the bin": ("back", _moved(to="{folder}/Barrel hoops.md"), "side_file"),
    "the page comes back under another name": ("back", _moved(to="{kb}Notes/Barrel hoops (2).md"), "side_file"),
    "the page comes back as an entity": ("back", lambda plan, frame: _moved(
        to=f"{frame['save']['entities']}Hoops.md")(plan, frame), "page_unported"),
    "the page comes back as a page that every save shares": ("back", _moved(to="{kb}Notes/index.md"), "not_ported"),
    "the page comes back among the registries": ("back", _moved(to="{kb}_Schema/hoops.md"), "policy_change"),
    "the page comes back as a file": ("back", _moved(to="{kb}Notes/hoops.txt"), "not_ported"),
    "a bin that nobody stated": ("bin", _side(lambda _plan, side: side.update(folder="")), "not_ported"),
    "another file than the side file": (
        "bin", _side(lambda plan, side: side.update(page=f"{plan.kb}Notes/chart.bin")), "side_file"),
    "another file than the side file goes": (
        "back", _side(lambda plan, side: side.update(page=f"{plan.kb}Notes/chart.bin")), "side_file"),
    "a temporary in another folder": (
        "bin", _side(lambda plan, side: side.update(way={"placed": f"{plan.kb}Notes/.exomem-pending-1"})), "side_file"),
    "a temporary that a reader lists": (
        "bin", _side(lambda plan, side: side.update(way={"placed": f"{plan.names['folder']}/chart.bin"})), "side_file"),
    "a side file that names another page": ("bin", _said(original_path="Notes/Another.md"), "side_file"),
    "a side file that names none": ("bin", _said(original_path=None), "side_file"),
    "a side file that is no JSON": ("bin", _side(lambda _plan, side: side.update(text="barrel")), "side_file"),
    "a side file that is a list": ("bin", _side(lambda _plan, side: side.update(text="[]")), "side_file"),
    "a side file with a field twice": ("bin", _side(lambda _plan, side: side.update(
        text=side["text"].replace("{", '{"original_path": "x",', 1))), "side_file"),
    "a side file with an unknown field": ("bin", _said(invented=True), "statement_removed"),
    "a side file that is not the one of the store": ("back", _said(deleted_by="another"), "side_file"),
    "nobody knows where the new place is": (
        "bin", lambda plan, frame: frame["save"]["inputs"]["places"]["paths"].pop(plan.new), "unplaced"),
}


@pytest.mark.parametrize("case", PLANS_REFUSED)
def test_a_plan_that_is_no_page_and_its_side_file_leaves_no_row(ways: dict[str, Any], case: str) -> None:
    """A person would find the page at two places or at none, or an entry in the bin that names another page."""
    way, edit, refusal = PLANS_REFUSED[case]
    plan = ways[way]
    before = plan.fresh()
    assert plan.save(edit=lambda frame: edit(plan, frame)) == {"refused": refusal}
    assert plan.tables() == before
    assert list(plan.journal.iterdir()) == []


@pytest.mark.parametrize(("fields", "refusal"), [
    ({"invented_removals": ["a statement"]}, "statement_removed"),
    ({"original_path": "Notes/Another.md"}, "side_file"),
], ids=["a statement was taken out of the page", "the side file names another page"])
def test_a_stored_side_file_that_says_something_else_brings_no_page_back(
    ways: dict[str, Any], fields: dict[str, Any], refusal: str,
) -> None:
    """A person would get a statement back that they had taken out of every page."""
    plan = ways["back"]
    text = json.dumps({**json.loads(plan.write["side"]["text"]), **fields}, indent=2)
    sha256 = hashlib.sha256(text.encode()).hexdigest()
    revision = plan.write["side"]["way"]["dropped"][0]
    before = plan.fresh(("UPDATE store_binaries SET sha256 = ? WHERE path = ?", sha256, plan.side), ("DELETE FROM sensitivity_owed",))
    said = _side(lambda _plan, side: side.update(text=text, way={"dropped": [revision, sha256]}))
    assert plan.save(edit=lambda frame: said(plan, frame)) == {"refused": refusal}
    assert plan.tables() == before
    assert list(plan.journal.iterdir()) == []


def _state(plan: Any) -> tuple[list[str], list[tuple], list[tuple]]:
    """Where the page stands, the store's record of the side file and what waits for the projector."""
    return (plan.places(), plan.sql("SELECT path FROM store_binaries WHERE path = ?", plan.side),
            plan.sql("SELECT path, operation, from_path FROM store_projection_queue ORDER BY rowid"))


def _expected(plan: Any, way: str) -> tuple[list[str], list[tuple], list[tuple]]:
    side = (plan.side, "move", plan.names["temporary"]) if way == "bin" else (plan.side, "delete", None)
    return ([plan.new], [(plan.side,)] * (way == "bin"), [(f"{plan.kb}log.md", "write", None), (plan.new, "move", plan.old), side])


@pytest.mark.parametrize("way", WAYS)
def test_an_engine_that_dies_leaves_all_of_the_save_or_nothing(ways: dict[str, Any], way: str) -> None:
    """A person would have a page in the bin without its side file, or a second entry after the retry."""
    plan = ways[way]
    for point in BEFORE:
        before = plan.fresh()
        token = moving._token()
        assert "died" in plan.save(point, token=token), point
        assert plan.tables() == before, point
        assert "revision" in plan.save(token=token), point
        assert _state(plan) == _expected(plan, way), point
    for point in AFTER:
        plan.fresh()
        token = moving._token()
        assert "died" in plan.save(point, token=token), point
        after = plan.tables()
        assert _state(plan) == _expected(plan, way), point
        assert plan.save(token=token) == {"refused": "token_used"}, point
        assert plan.tables() == after, point


@pytest.mark.parametrize("way", WAYS)
def test_the_journal_and_the_outcome_hold_no_side_file(ways: dict[str, Any], way: str) -> None:
    """The words of a page would stand in one more place, and the service would warm a page that is in the bin."""
    plan = ways[way]
    plan.fresh()
    ((old,),) = plan.sql("SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", plan.old)
    made = plan.save()
    assert made.keys() == {"revision", "timings"}
    (file,) = plan.journal.iterdir()
    text = file.read_text(encoding="utf-8")
    kept = {line["path"]: line["body"] for line in map(json.loads, filter(None, text.split("\n"))) if "path" in line}
    assert kept.keys() == {plan.old, f"{plan.kb}log.md"} and kept[plan.old] == old
    assert ".meta.json" not in text and "frontmatter_snapshot" not in text
    result = plan.meta(f"core.result.{plan.token}")
    assert ".meta.json" not in result and "frontmatter_snapshot" not in result and "Six hoops" not in result
    pages = json.loads(result)["intents"][-1]
    # A page in the bin is not one that a reader follows, and no way makes a page.
    assert sorted(pages["wrote"]) == sorted([f"{plan.kb}log.md", *([plan.new] if way == "back" else [])])
    assert (pages["created"], pages["moved"]) == ([], [[plan.old, plan.new]])
    trail = plan.sql("SELECT path, operation, from_path FROM store_audit WHERE revision = ? ORDER BY seq", made["revision"])
    side = (plan.side, "move", plan.names["temporary"]) if way == "bin" else (plan.side, "delete", None)
    assert trail == [(f"{plan.kb}log.md", "write", None), (plan.old, "move", None), (plan.new, "move", plan.old), side]


@pytest.mark.parametrize("way", WAYS)
def test_the_way_is_planned_again_in_the_turn_when_another_writer_came_first(ways: dict[str, Any], way: str) -> None:
    """Each save of another client would stop every delete, or a delete would go past what that client had just saved."""
    plan = ways[way]
    other = ("UPDATE store_mode SET revision = revision + 1",)

    def meanwhile(*statements: tuple) -> Callable[[], None]:
        def write() -> None:
            for statement in _filled(plan, [other, *statements]):
                plan.sql(*statement)

        return write

    plan.fresh()
    ((revision,),) = plan.sql("SELECT revision FROM store_mode")
    assert plan.save("late", meanwhile())["revision"] == revision + 2
    assert _state(plan) == _expected(plan, way)
    for case, (its, statements, refusal) in REFUSED.items():
        if its == way and refusal in ("conflict", "side_file", "case_twin"):
            plan.fresh()
            assert plan.save("late", meanwhile(*statements)) == {"refused": refusal}, case
            assert plan.trail() == [], case


@pytest.mark.parametrize("way", WAYS)
def test_a_way_that_waited_behind_another_save_gives_its_turn_back(ways: dict[str, Any], way: str) -> None:
    """Catches a deletion or a return that trusts a look at the files from before the other save, and one that leaves a trace."""
    plan = ways[way]
    plan.gives_its_turn_back()
    assert _state(plan) == _expected(plan, way)


# --- Beside the running service ------------------------------------------------------------------------------------------


def beside(root: Path, way: str, page: str) -> None:
    """One way of a page in the vault that a service serves, by the engine under the vault's own boundary."""
    import second_writer_process
    from read_conformance import environment

    environment.isolate(root)
    os.environ.update({**second_writer_process.LEASE, "EVERMATTER_VAULT_PATH": str(root / "vault"),
                       "EVERMATTER_WRITER_LEASE_URL": os.environ["SECOND_WRITER_COORDINATOR"]})
    from evermatter import layout, mutation_lock, save_protocol, writer_lease
    from evermatter.collection_store import connection

    vault = root / "vault"
    layout.bind(vault)
    connection.wal_reset_fixed = lambda *_version: True  # the processes write in turn
    manager = writer_lease.get_manager()
    files = manager._mutation_coordinator_for(vault)
    boundary = save_protocol.Boundary(
        lock=files.lock_path, waiters=mutation_lock._waiters_lock_path(files.lock_path), holder=files.metadata_path,
        generation=writer_lease._commit_generation_path(manager.config.state_dir, vault),
    ).frame()
    private = Path(tempfile.mkdtemp(prefix="core-", dir=root))
    slots = root / "slots.json"
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        bench = Bench(root, "root", handle)
        bench.commits = lambda change: _landed(engine(bench, private, change, boundary=boundary), change)
        if slots.exists():
            bench.bin = json.loads(slots.read_text(encoding="utf-8"))
        made = (bench.to_bin if way == "bin" else bench.back)(page)
        slots.write_text(json.dumps(bench.bin), encoding="utf-8")
    print(json.dumps({"made": made}))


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


def test_a_page_that_the_core_put_in_the_bin_is_gone_for_the_service_until_it_is_back(services: Any) -> None:
    """A person would still find a page that they had put in the bin, or not find it again after they brought it back."""
    root, url, running = services
    page, title = "Insights/Harbor tide log.md", "Harbor tide log"

    def rests() -> None:
        """The store thread derives the classes of a new file by itself. Until then the engine hands the next save back."""
        assert running.ask("settle")
        ends = time.monotonic() + 60
        while waits := running.ask("rows", "SELECT key FROM sensitivity_owed UNION SELECT path FROM store_derivation_queue "
                                           "UNION SELECT item FROM sensitivity_removals WHERE inputs IS NOT NULL"):
            assert time.monotonic() < ends, waits
            time.sleep(0.2)

    def goes(way: str) -> str:
        rests()
        done = subprocess.run([sys.executable, __file__, "beside", str(root), way, page], check=False,
                              env={**os.environ, "SECOND_WRITER_COORDINATOR": url}, capture_output=True, text=True)
        assert '"made"' in done.stdout, done.stdout[-2000:] + done.stderr[-4000:]
        assert running.ask("settle")
        return json.loads(done.stdout.splitlines()[-1])["made"]

    def said(tool: str, **arguments: Any) -> dict[str, Any]:
        return running.ask("call", tool, arguments)

    def observe(text: str) -> None:
        links = [{"relation": "supports", "page": "Lighthouse keeper roster"}]
        reply = said("add_observation", note="Harbor tide log", category="finding", text=text, links=links)
        assert "after_hash" in json.dumps(reply), reply

    def finds(query: str) -> bool:
        reply = said("search_memory", query=query)
        assert not reply["error"], reply
        return title in [hit["title"] for hit in reply["reply"].get("hits", [])]

    observe("Kelp was counted along the breakwater, says [[Lighthouse keeper roster]].")
    assert page in json.dumps(said("read_page", page="Harbor tide log")), "the service has the page in its caches"
    assert finds("kelp counted along the breakwater")
    first = goes("bin")
    assert first.startswith("_trash/") and not (root / "vault" / page).exists()
    assert "Kelp" in (root / "vault" / first).read_text(encoding="utf-8")
    assert json.loads((root / "vault" / f"{first}.meta.json").read_text(encoding="utf-8"))["original_path"] == page
    assert "Kelp was counted" not in json.dumps(said("read_page", page="Harbor tide log"))
    assert not finds("kelp counted along the breakwater")
    assert goes("back") == page
    assert not (root / "vault" / first).exists() and not (root / "vault" / f"{first}.meta.json").exists()
    assert "Kelp was counted" in json.dumps(said("read_page", page="Harbor tide log"))
    assert finds("kelp counted along the breakwater")
    observe("Barnacles were counted on the pier.")
    assert finds("barnacles counted on the pier")
    assert "Barnacles were counted" in json.dumps(said("read_page", page="Harbor tide log"))
    second = goes("bin")
    assert "Barnacles" in (root / "vault" / second).read_text(encoding="utf-8")
    assert not finds("barnacles counted on the pier")


ROLES: dict[str, Callable[[Path, str, Path], None]] = {
    "python": lambda *place: twin(*place[:2], "python", place[2]), "core": lambda *place: twin(*place[:2], "core", place[2]),
    "plans": plans, "ends": ends, "hands": hands,
}

if __name__ == "__main__" and sys.argv[1] == "beside":
    beside(Path(sys.argv[2]), *sys.argv[3:])
elif __name__ == "__main__":
    ROLES[sys.argv[3]](Path(sys.argv[1]), sys.argv[2], Path(sys.argv[4]))
else:
    from test_save_commit import coordinator_url, save_binary, template  # noqa: F401
