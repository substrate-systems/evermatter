"""The engine's own transaction against states of the store, ends and disks that no other test gives it.

The engine's own transaction (`save/txn.rs`) commits one saved plan again and again on the same store. Python plans the
save once, or for a row what the engine plans it from, and then each case takes a fraction of a second. A case changes one thing in the store or in the plan, or ends
the engine at some moment, and looks at every table. Each case notices one deliberate change of the engine's code that
the unit tests of the engine let pass.

The last two tests run the real service. In one, a client sends a save again while another save waits in the queue. In the
other, Python and the engine save at once, while the engine is killed at random moments.

Run it with ``PYTHONPATH=tests:src:benchmarks:native pytest native/test_save_commit_hostile.py``. It builds the engine with cargo, or
uses what ``EVERMATTER_SAVE_TEST_BINARY`` and ``EVERMATTER_READ_ENGINE_BINARY`` name.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import random
import resource
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / folder) for folder in ("native", "tests", "benchmarks")]  # both have a `test_save_route`

import test_store_second_writer  # noqa: E402
from test_read_door_service import created, store_mode_service  # noqa: E402
from test_read_engine import built_engine  # noqa: E402, F401
from test_save_chain import CALLS, EARLIER  # noqa: E402
from test_save_commit import (  # noqa: E402, F401
    NOTE,
    OBSERVE,
    Process,
    arranged,
    planned,
    save_binary,
)
from test_save_commit import ROSTER as TIDE  # noqa: E402
from test_save_route import _switched_back  # noqa: E402
from test_store_save_settling import sent_after_a_start  # noqa: E402
from test_store_second_writer import coordinator, refusal, serve  # noqa: E402

from evermatter import (  # noqa: E402
    kbdir,
    layout,
    save_place,
    save_protocol,
    save_route,
    save_settle,
    state_paths,
)
from evermatter.collection_store import connection, native_operands, schema  # noqa: E402
from evermatter.mutation_lock import VaultMutationCoordinator  # noqa: E402

pytestmark = pytest.mark.timeout(600)

KELP, LINKED = "Insights/Kelp survey.md", "Insights/Lighthouse keeper roster.md"
COOPERATIVE = "Entities/Organizations/Marlowe Tide Cooperative.md"
LONG_AGO = "2020-01-01T00:00:00Z"
#: The clock of the rows, so that two runs of one save write the same bytes.
TURN_NS = 1_900_000_000_000_000_000
#: A register whose rows have a date for the agenda, a link to a page and a total for each day.
LANDINGS_ID = "00000000-0000-4000-8000-0000000000f7"
LANDINGS = f"""---
type: collection
exomem_id: {LANDINGS_ID}
title: Kelp landings
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage: {{strategy: sqlite, source: Items, format_version: 1}}
dated: {{starts: day}}
rollups:
  by_day: {{bucket: day, timestamp: day, values: {{weight: [count, sum, min, max, latest]}}}}
item_schema:
  natural_key: [boat]
  fields:
    boat: {{type: string, required: true}}
    day: {{type: date}}
    weight: {{type: number}}
    log: {{type: link}}
---
"""
#: What the service still builds of the register. Until then a row may lack its entry in an index.
UNBUILT = """SELECT 1 FROM rollup_definitions WHERE collection_id = ?1 AND state <> 'ready'
UNION ALL SELECT 1 FROM item_reference_state WHERE collection_id = ?1 AND NOT ready
UNION ALL SELECT 1 FROM item_date_state WHERE collection_id = ?1 AND NOT ready
UNION ALL SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM item_reference_state WHERE collection_id = ?1)"""
#: Where a date, a link and a total of a row are found again.
FOUND_BY = {"item_dates", "item_references", "rollup_buckets"}
#: Two pasted texts that are kept as sources. Each adds lines to the index of the sources, to the vault's index and to the log.
FIRST_LETTER, LETTER = (
    ("save_source", {"title": title, "source_kind": "letter", "content": f"The guild {says}.\n"}, key)
    for title, says, key in (("Letter of the oyster guild", "asks for new lamps", "key-first-letter"),
                             ("Answer of the oyster guild", "thanks for its new lamps", "key-letter")))
Edit = Callable[[dict[str, Any]], object]
Statement = tuple[Any, ...]


class Planned:
    """A save that Python planned, which the engine commits on the same store as often as a test asks. The engine plans a
    ``row`` itself, each time, and only the grant of the ``call`` counts."""

    #: The files that the save places, which are no pages.
    files: tuple[Path, ...] = ()

    def __init__(self, root: Path, url: str, call: tuple, binary: str, row: dict[str, Any] | None = None) -> None:
        self.binary, self.token = binary, save_protocol.new_token()
        self.store = root / "state" / state_paths.vault_state_key(root / "vault") / connection.STORE_FILENAME
        with closing(sqlite3.connect(self.store)) as before:  # `kept` has to hold a save that is still in the log
            before.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        process = Process("core", root, url)
        assert process.ask("core", "late", self.token, None, *call) == "late"
        process.child.kill()
        process.child.wait()
        self.private = root / f"core-{self.token}"
        self.frame = json.loads((self.private / "plan.json").read_text(encoding="utf-8"))
        if row is not None:
            self.frame["save"].update(row=row, command=row["tool"], args=row["args"], again=True)
        self.gate, self.journal = self.private / "gate.json", Path(self.frame["grant"]["journal"])
        self.vault = root / "vault"
        self.files = tuple(self.vault / write["page"] for write in self.frame["save"]["writes"] if write["kind"] == "original")
        self.generation = Path(self.frame["grant"]["boundary"]["generation"])
        self.log = Path(f"{self.store}-wal")
        self._forget_log()
        self.kept = self.store.read_bytes()

    def _forget_log(self) -> None:
        for name in ("-wal", "-shm"):
            Path(f"{self.store}{name}").unlink(missing_ok=True)

    def fresh(self, *changes: Statement) -> dict[str, list[str]]:
        """The store before the save, in the same file, after what another writer did to it. Gives its rows."""
        self._forget_log()
        with self.store.open("r+b") as file:
            file.write(self.kept)
            file.truncate()
        shutil.rmtree(self.journal)
        self.journal.mkdir(mode=0o700)
        for file in self.files:
            file.unlink(missing_ok=True)
        for statement in changes:
            self.sql(*statement)
        return self.tables()

    def sql(self, statement: str, *values: Any) -> list[tuple]:
        with closing(sqlite3.connect(self.store)) as store, store:
            return store.execute(statement, values).fetchall()

    def tables(self) -> dict[str, list[str]]:
        """Every row of every table, the full-text tables' own ones too."""
        with closing(sqlite3.connect(self.store)) as store:
            # An index over the rows of a collection calls these functions.
            native_operands.register_native_operands(store, databases={native_operands.FileRole.STORE: "main"})
            assert store.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert store.execute("PRAGMA foreign_key_check").fetchall() == []
            names = store.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
            return {name: sorted(map(repr, store.execute(f'SELECT * FROM "{name}"'))) for (name,) in names.fetchall()}  # noqa: S608

    def start(self, point: str, token: str | None = None, edit: Edit | None = None, room: int | None = None) -> subprocess.Popen:
        self.token = token or save_protocol.new_token()
        frame = json.loads(json.dumps(self.frame))
        frame["save"].update(point=point, token=self.token, turn_ns=TURN_NS)
        frame["grant"]["expires_ns"] = time.clock_gettime_ns(time.CLOCK_BOOTTIME) + 60_000_000_000
        if edit is not None:
            edit(frame)
        answers, said = os.pipe()
        with pytest.MonkeyPatch.context() as patch:  # the end of a test takes away what a fixture set in its course
            patch.setenv(planned.BINARY, self.binary)
            arguments, env = planned.command(frame, self.private, said)

        def limited() -> None:
            if room is not None:  # a write past it fails, as on a disk that is full
                signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
                resource.setrlimit(resource.RLIMIT_FSIZE, (room, room))

        engine = subprocess.Popen(
            [self.binary, *arguments[1:]], env=env, pass_fds=[said], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, text=True, preexec_fn=limited,
        )
        os.close(said)
        engine.answers = os.fdopen(answers)
        return engine

    def save(self, point: str = "none", meanwhile: Callable[[], object] | None = None, **options: Any) -> dict[str, Any]:
        """What the engine says. At ``late`` and ``held`` it stops, and ``meanwhile`` happens. A file of the save gets its
        name here, as from the service that the engine asks for it."""
        engine = self.start(point, **options)

        def told(line: str) -> str:
            engine.stdin.write(line + "\n")
            engine.stdin.flush()
            return engine.answers.readline()

        said = engine.answers.readline()
        if meanwhile is not None:
            assert json.loads(said) == point
            meanwhile()
            said = told("go")
        if self.files and said and (asked := json.loads(said)).get("op") == "confirm":
            bound = kbdir.bound()
            kbdir.bind(layout.managed_of(self.vault))  # the service has bound its vault, and this process none
            try:
                named = partial(save_place.place, self.vault, [])
                said = told(json.dumps(save_protocol._confirmed(asked, lambda _token: asked["governance"], named)))
            finally:
                kbdir.bind(bound)
        engine.communicate(timeout=60)
        engine.answers.close()
        return json.loads(said or json.dumps({"died": engine.returncode}))

    def gives_its_turn_back(self) -> None:
        """Another save comes while this one waits. The engine refuses it and leaves nothing, and takes it after another look."""
        before, token = self.fresh(), save_protocol.new_token()
        written = self.generation.read_text() if self.generation.exists() else ""
        looked_at = int(written.strip() or 0)

        def looked(frame: dict[str, Any]) -> None:
            frame["save"]["looked_at"] = looked_at

        def other() -> None:
            self.generation.write_text(str(looked_at + 1))

        assert self.save("late", other, token=token, edit=looked) == {"refused": "looked_before"}
        assert self.tables() == before
        assert list(self.journal.iterdir()) == []
        looked_at += 1
        assert "revision" in self.save(token=token, edit=looked)

    def meta(self, key: str) -> str | None:
        return next((value for (value,) in self.sql("SELECT value FROM store_meta WHERE key = ?", key)), None)


@pytest.fixture(scope="module")
def saves(tmp_path_factory, save_binary) -> Iterator[dict[str, Planned]]:  # noqa: F811
    """The save of a new note, of an observation that links another page, of an edit, of a recap and of a row. The recap has
    a vault of its own, because the first one of a vault makes more than a plan of this proof can say. The row is there."""
    with (pytest.MonkeyPatch.context() as patch, arranged(_built(tmp_path_factory)) as (root, url),
          arranged(_built(tmp_path_factory)) as (second, its_url)):
        with serve(second, its_url) as running:
            reply = sent_after_a_start(running, EARLIER)
            assert refusal(reply) is None, reply
            row = _row(running)
        patch.setenv(planned.BINARY, save_binary)
        yield {
            **{name: Planned(root, url, call, save_binary) for name, call in (
                ("note", NOTE), ("unit", OBSERVE), ("edit", CALLS["edit"]))},
            "recap": Planned(second, its_url, CALLS["recap"], save_binary),
            "row": Planned(second, its_url, NOTE, save_binary, row),
        }


@pytest.fixture(scope="module")
def letter(tmp_path_factory, save_binary) -> Iterator[Planned]:  # noqa: F811
    """The save of a source, in a vault that has one of its kind already."""
    with (pytest.MonkeyPatch.context() as patch, arranged(_built(tmp_path_factory)) as (root, url)):
        with serve(root, url) as running:
            reply = sent_after_a_start(running, FIRST_LETTER)
            assert refusal(reply) is None, reply
            assert running.ask("settle")
        patch.setenv(planned.BINARY, save_binary)
        yield Planned(root, url, LETTER, save_binary)


@pytest.fixture(scope="module")
def paper(tmp_path_factory, save_binary) -> Iterator[Planned]:  # noqa: F811
    """The save of a text as evidence, in a vault that keeps one there already."""
    import test_save_original  # here, because it puts `tests` before `native`, and both have a `test_save_route`

    first, second = (("save_evidence", {"scope": "Library", "category": "exports", "name": name, "text": f"Lamps of {name}.\n"}, key)
                     for name, key in (("may.txt", "key-first-paper"), ("june.txt", "key-paper")))
    with (pytest.MonkeyPatch.context() as patch, arranged(_built(tmp_path_factory)) as (root, url)):
        with serve(root, url) as running:
            reply = sent_after_a_start(running, first)
            assert refusal(reply) is None, reply
            assert running.ask("settle")
        patch.setenv(planned.BINARY, save_binary)
        (root / test_save_original.ORDER).write_text(json.dumps({"form": "text"}), encoding="utf-8")
        with pytest.MonkeyPatch.context() as driver:
            driver.setattr(test_store_second_writer, "DRIVER", Path(test_save_original.__file__))  # its plans have the file
            planned_paper = Planned(root, url, second, save_binary)
        yield planned_paper


#: Each of the four saves of a note, and one of a row.
EACH = pytest.mark.parametrize("name", ["unit", "note", "edit", "recap", "row"])


def _row(running: Process) -> dict[str, Any]:
    """What the engine plans a row from, in a new register that has one row for the same day already."""
    def landed(boat: str, weight: float) -> dict[str, Any]:
        return {"collection": "Kelp landings", "why": "An invented landing.", "item": {
            "boat": boat, "day": "2030-03-02", "weight": weight, "log": "[[Lighthouse keeper roster]]"}}

    for call in (("manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": "Records/Kelp landings/_collection.md", "manifest_text": LANDINGS, "why": "An invented register."}}),
                 ("add_record", landed("Heron", 2.5))):
        assert refusal(reply := running.ask("call", *call)) is None, reply
    ends = time.monotonic() + 60
    while running.ask("rows", UNBUILT, LANDINGS_ID):
        assert time.monotonic() < ends, "the service did not build the indexes of the register"
        time.sleep(0.1)
    assert running.ask("settle")
    given = {"release": "1.0", "audience": "owner", "surface": "mcp", "receipt_id": None, "idempotency_key": None,
             "request_id": "00000000-0000-4000-8000-0000000000aa", "ids": [f"{number:08x}" * 4 for number in range(1, 9)],
             "at_ns": TURN_NS, "day": time.strftime("%Y-%m-%d", time.gmtime(TURN_NS // 10**9))}
    call = landed("Brent", 4.5)
    return {"tool": "add_record", "args": call, "given": given, "state": running.ask("row state", call)}


def _built(folders: pytest.TempPathFactory) -> tuple[Path, Path]:
    """The vault of the second writer's tests. On a busy machine Python can refuse the policy of its own fixture as
    stale, before any save of the engine, so the build has three tries."""
    for tries_left in (2, 1, 0):
        base = folders.mktemp("hostile")
        root = base / "work"
        root.mkdir()
        try:
            with coordinator(root) as url, Process("build", root, url) as process:
                process.answer()
                assert process.ask("settle")
        except AssertionError:
            if not tries_left:
                raise
            continue
        shutil.copytree(root, base / "template", symlinks=True)
        return root, base / "template"
    raise AssertionError("unreachable")


def _meta(key: str, value: str) -> Statement:
    return "INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)", key, value


def _held(path: str) -> Statement:
    return "INSERT INTO store_held(path, kind, detected_at) VALUES (?, 'edit', ?)", path, LONG_AGO


def _moving(path: str) -> Statement:
    return "INSERT OR REPLACE INTO store_projection_queue VALUES (?, 1, 'move', 'Insights/Older name.md', ?)", path, LONG_AGO


def _named_by(value: str) -> Statement:
    return _meta("sensitivity_name_rule", value)


def _private(path: str) -> Statement:
    return "INSERT INTO sensitivity_support SELECT item_id, 'health', 'own' FROM sensitivity_items WHERE key = ?", path


#: What the store holds that the save must not pass by, the save, and the refusal.
STANDS_IN_THE_WAY: dict[str, tuple[str, list[Statement], str]] = {
    "the page has an outside edit that a person has to settle": ("unit", [_held(TIDE)], "path_held"),
    "the new page's path has one": ("note", [_held(KELP)], "path_held"),
    "the page could not be derived": ("unit", [(
        "INSERT INTO store_derivation_queue(path, revision, operation, queued_at, failed_code) "
        "VALUES (?, 2, 'derive', ?, 'BROKEN')", TIDE, LONG_AGO)], "path_failed"),
    "the page's file waits for its rename": ("unit", [_moving(TIDE)], "move_pending"),
    "the linked page's file does": ("unit", [_moving(LINKED)], "move_pending"),
    "the linked page is another one now": ("unit", [("UPDATE store_pages SET revision = 6 WHERE path = ?", LINKED)], "conflict"),
    "the store is one of two that went apart": ("note", [_meta("replica_divergence", "{}")], "store_diverged"),
    "a newer release changed the store's form": (
        "note", [_meta("schema_version", str(max(schema.SCHEMA_VERSION, 26) + 1))], "store_schema"),
    "a newer release changed the catalogue's form": (
        "note", [("UPDATE meta SET value = '24' WHERE key = 'schema_version'",)], "store_schema"),
    "the store was restored from a copy": ("note", [_meta("instance_id", "another one")], "identity_mismatch"),
    "the vault went back to files": ("note", [("UPDATE store_mode SET mode = 'file'",)], "file_mode"),
    "a page differs from the new one by letter case": ("note", [(
        "INSERT INTO store_path_keys VALUES ('insights/KELP survey.md', 'insights/kelp survey.md', 'kelp survey')",
    )], "case_twin"),
    "a folder differs from the new one by letter case": ("note", [
        ("DELETE FROM store_path_keys WHERE path GLOB 'Insights/*'",),
        ("INSERT INTO store_path_keys VALUES ('INSIGHTS/Older name.md', 'insights/older name.md', 'older name')",),
    ], "case_twin"),
    "Python still moves the links to the page": (
        "unit", [("INSERT INTO graph_dependency_pass VALUES (?, 2, '[]', 0, 0, '')", TIDE)], "dependents"),
    "a private page says that the new page rests on it": ("note", [_private(LINKED), (
        "INSERT INTO sensitivity_claims SELECT item_id, 'kelp survey', 1, 'Kelp survey' FROM sensitivity_items WHERE key = ?",
        LINKED)], "class_scope"),
    "the new page's name carries the class of a page that is gone": ("note", [(
        "INSERT INTO sensitivity_retired(lookup_key, class, reverse) VALUES ('kelp survey', 'health', 1)",
    ), _named_by("[3, 3, null]")], "class_scope"),
    "the classes of the page are still to be derived": (
        "unit", [("INSERT INTO sensitivity_owed(key, cited) VALUES (?, 0)", TIDE)], "lineage_owed"),
    "nobody could read the page's file": ("unit", [_meta(f"sensitivity_unread:{TIDE}", "1")], "lineage_owed"),
    "nobody read the page's file yet": ("unit", [_meta(f"sensitivity_untold:{TIDE}", "1")], "lineage_owed"),
    "nobody could read the new page's file": ("note", [_meta(f"sensitivity_unread:{KELP}", "1")], "lineage_owed"),
    "an older release named the items": ("unit", [_named_by("[2, 3, null]")], "name_rule"),
    "a newer release named them": ("unit", [_named_by("[4, 3, null]")], "name_rule"),
    "nothing says how the items are named": ("note", [("DELETE FROM store_meta WHERE key = 'sensitivity_name_rule'",)], "name_rule"),
    "a release without the statement wrote here": ("note", [("DROP TRIGGER sensitivity_name_rule_gone",)], "name_rule"),
}


@pytest.mark.parametrize("case", STANDS_IN_THE_WAY)
def test_a_save_that_the_store_does_not_allow_leaves_no_row(saves: dict[str, Planned], case: str) -> None:
    """A person would lose an outside edit, see a private page open, or find two files where one was, because the engine
    saved past a state that Python settles first."""
    name, changes, refusal = STANDS_IN_THE_WAY[case]
    before = saves[name].fresh(*changes)
    assert saves[name].save() == {"refused": refusal}
    assert saves[name].tables() == before
    assert list(saves[name].journal.iterdir()) == []


def _goes_back_without(save: Planned, page: str) -> None:
    save.fresh()
    assert "revision" in save.save()  # with the page it is made
    save.fresh()
    assert save.sql("SELECT path FROM store_pages WHERE path = ?", page) == [(page,)]
    before = save.fresh(("DELETE FROM store_pages WHERE path = ?", page))
    assert save.save() == {"refused": "conflict"}
    assert save.tables() == before
    assert list(save.journal.iterdir()) == []


@pytest.mark.parametrize("name", ["note", "unit", "edit", "recap"])
def test_a_save_without_the_shared_log_goes_back(saves: dict[str, Planned], name: str) -> None:
    """Catches a core that stores the page without its line in the log, or begins a new log. Python makes this save."""
    _goes_back_without(saves[name], "log.md")


def test_an_evidence_without_the_shared_log_goes_back(paper: Planned) -> None:
    """The same for a kept text."""
    _goes_back_without(paper, "log.md")


@pytest.mark.parametrize("page", ["log.md", "Sources/index.md"])
def test_a_source_without_a_page_that_all_sources_share_goes_back(letter: Planned, page: str) -> None:
    """Catches a core that stores the source without its line there, or begins the missing page anew. Python makes this save."""
    _goes_back_without(letter, page)


#: A store whose release can remove a Source for good has this table. An older store does not.
REMOVALS = (
    "CREATE TABLE IF NOT EXISTS store_removals(id INTEGER PRIMARY KEY AUTOINCREMENT, reference TEXT, removed_at REAL NOT NULL, "
    "revision INTEGER NOT NULL, state TEXT NOT NULL, returned INTEGER NOT NULL, work TEXT NOT NULL) STRICT",)
REMOVED = (
    "INSERT INTO store_removals(reference, removed_at, revision, state, returned, work) "
    "VALUES ('An older chart', 1.0, 2, 'done', 0, '{}')",)
#: The saves that file a Source or an original: the fixture, and the command that the engine is told in place of its own one.
FILES_A_SOURCE = {
    "a source": ("letter", "save_source"),
    "a text as evidence": ("paper", "save_evidence"),
    "a change of a file": ("letter", "manage_memory_file"),
    "a pack": ("letter", "manage_packs"),
    "an original under another command": ("paper", "edit_note"),
}


def _under(command: str, **options: Any) -> Edit:
    return lambda frame: frame["save"].update(command=command, **options)


@pytest.mark.parametrize("name", ["letter", "paper"])
def test_a_source_is_filed_while_the_store_names_no_removed_one(request: pytest.FixtureRequest, name: str) -> None:
    """Catches a core that fails on a store without the table, or that leaves each save of a Source to Python for a table
    that is empty."""
    save = request.getfixturevalue(name)
    for changes in ([("DROP TABLE IF EXISTS store_removals",)], [REMOVALS]):
        save.fresh(*changes)
        assert "revision" in save.save(), changes


@pytest.mark.parametrize("case", FILES_A_SOURCE)
def test_a_removed_source_does_not_come_back_through_the_core(request: pytest.FixtureRequest, case: str) -> None:
    """Catches a core that files a Source again which its owner removed for good. The core cannot tell which one it is, so a
    single row leaves each of these saves to Python: one that stands before the plan, one that comes before the turn, and
    one that comes with a commit after which the turn makes its plan anew."""
    name, command = FILES_A_SOURCE[case]
    save = request.getfixturevalue(name)
    before = save.fresh(REMOVALS, REMOVED)
    assert save.save(edit=_under(command)) == {"refused": "sources_removed"}
    assert save.tables() == before
    assert list(save.journal.iterdir()) == []

    other_commit = "UPDATE store_mode SET revision = revision + 1"
    for meanwhile, again in (([REMOVED], False), ([REMOVED, (other_commit,)], True)):
        save.fresh(REMOVALS)
        kept: list[dict[str, list[str]]] = []

        def removal(save: Planned = save, meanwhile: list[Statement] = meanwhile, kept: list[dict[str, list[str]]] = kept) -> None:
            for statement in meanwhile:
                save.sql(*statement)
            kept.append(save.tables())

        assert save.save("late", removal, edit=_under(command, again=again)) == {"refused": "sources_removed"}, meanwhile
        assert [save.tables()] == kept
        assert list(save.journal.iterdir()) == []
    save.fresh(REMOVALS)  # control: the other commit alone stops none
    assert "revision" in save.save("late", lambda: save.sql(other_commit), edit=_under(command, again=True))


@EACH
def test_a_removed_source_stops_no_save_of_another_kind(saves: dict[str, Planned], name: str) -> None:
    """Catches a core that leaves every note and every row to Python from the first removal on."""
    saves[name].fresh(REMOVALS, REMOVED)
    assert "revision" in saves[name].save()


def _entity(frame: dict[str, Any]) -> None:
    page = "Entities/Organizations/Oyster Guild.md"
    text = "---\ntype: entity\nentity_type: organization\nname: Oyster Guild\n---\n\n# Oyster Guild\n"
    places = frame["save"]["inputs"]["places"]["paths"]
    frame["save"]["writes"].append({"kind": "create", "page": page, "text": text})
    places[page] = places[KELP]
    frame["save"]["inputs"]["entity_types"] = None  # so Python says that it cannot tell what names an Entity


@pytest.mark.parametrize(("edit", "refusal"), [
    (_entity, "page_unported"),
    (lambda frame: frame["save"]["inputs"]["places"].update(paths={}), "unplaced"),
    (lambda frame: frame["grant"].update(expires_ns=1), "no_lease"),
], ids=["a new entity, and no word of what names one", "a page whose place is guessed", "a lease that ended"])
def test_a_plan_that_is_not_the_engines_to_commit_leaves_no_row(saves: dict[str, Planned], edit: Edit, refusal: str) -> None:
    """A person would miss the mentions of a new entity, or two computers would write one vault at once."""
    before = saves["note"].fresh()
    assert saves["note"].save(edit=edit) == {"refused": refusal}
    assert saves["note"].tables() == before


@pytest.mark.parametrize("name", ["unit", "note"])
def test_a_save_whose_store_moved_before_its_turn_is_not_committed_from_the_old_plan(saves: dict[str, Planned], name: str) -> None:
    """A person would lose what another call saved a moment before. The plan of this proof cannot be made again."""
    for moved in ("UPDATE store_mode SET revision = revision + 1",
                  "UPDATE store_meta SET value = CAST(value + 1 AS TEXT) WHERE key = 'commit_seq'"):
        save = saves[name]
        save.fresh()
        assert save.save("late", lambda save=save, moved=moved: save.sql(moved)) == {"refused": "conflict"}
        assert save.sql("SELECT 1 FROM store_audit WHERE at > '2030'") == []


@EACH
def test_a_turn_that_loses_its_right_or_its_time_leaves_no_row(saves: dict[str, Planned], name: str) -> None:
    """A person would find a save in a store that was closed for a restore, or every other save would wait for this one."""
    save = saves[name]
    before, stood = save.fresh(), save.gate.read_text()
    try:
        closed = json.dumps({**json.loads(stood), "open": False})
        assert save.save("held", lambda: save.gate.write_text(closed)) == {"refused": "store_closed"}
    finally:
        save.gate.write_text(stood)
    assert save.save("held", lambda: time.sleep(0.9)) == {"refused": "deadline"}
    assert save.tables() == before


@EACH
def test_a_save_whose_time_ends_while_it_derives_its_pages_leaves_no_row(saves: dict[str, Planned], name: str) -> None:
    """Every other save would wait for one that derives the rows of its pages past its time. Such a save asks its worker no
    more, whose answer here would be `no_lease`. A row has no page to derive, so its time does not end there, and its worker
    is asked: for it this shows only that a save without its lease leaves nothing."""
    save = saves[name]
    before = save.fresh()
    assert save.save("underived") == {"refused": "no_lease" if name == "row" else "deadline"}
    assert save.tables() == before


@EACH
@pytest.mark.parametrize("held", ["turn_busy", "boundary_busy"])
def test_a_save_gives_way_to_another_writer_and_can_come_again(saves: dict[str, Planned], name: str, held: str) -> None:
    """A person would wait for as long as another program writes, or lose the save for good, because the try that met the
    other writer used up its token. The other writer holds the store itself, or the lock that each writer takes before it."""
    save, token = saves[name], save_protocol.new_token()
    before, lock = save.fresh(), Path(save.frame["grant"]["boundary"]["lock"])
    with closing(sqlite3.connect(save.store, isolation_level=None)) as store, lock.open("rb+") as boundary:
        other = {"turn_busy": lambda: store.execute("BEGIN IMMEDIATE"),
                 "boundary_busy": lambda: fcntl.flock(boundary, fcntl.LOCK_EX)}[held]
        assert save.save("late", other, token=token) == {"refused": held}
    assert save.tables() == before
    assert "revision" in save.save(token=token)


@EACH
def test_a_save_that_waited_behind_another_one_gives_its_turn_back(saves: dict[str, Planned], name: str) -> None:
    """Every other writer would wait for a walk of the whole vault, or a page would be stored with the links of before the
    other save. The worker looks at the files again and sends the save once more under the same token."""
    saves[name].gives_its_turn_back()


def test_a_source_that_waited_behind_another_save_gives_its_turn_back(letter: Planned) -> None:
    """Catches a source that is stored with the lines that the index pages had before the other save."""
    letter.gives_its_turn_back()


def test_a_save_leaves_the_marks_that_other_processes_follow(saves: dict[str, Planned]) -> None:
    """A person would read an old page after a save, because the service's caches did not learn that the store moved."""
    save = saves["note"]
    save.fresh()
    generation = save.generation.read_text()
    first = save.save()
    assert save.generation.read_text() != generation
    assert (save.meta("core.commits"), save.meta("core.revisions"), save.meta("core.mixed")) == ("1", "1", None)
    assert first["revision"] == save.sql("SELECT revision FROM store_mode")[0][0]
    after = save.tables()
    assert save.save(token=save.token) == {"refused": "token_used"}
    assert save.tables() == after, "one token saved twice"
    save.fresh()
    save.save(edit=lambda frame: frame["save"].update(collection_free=False))
    assert save.meta("core.mixed") == "1"
    save.fresh()
    names = save.meta("vault_store_entity_names")

    def mended(frame: dict[str, Any]) -> None:
        ((revision, sha256, size),) = save.sql("SELECT revision, sha256, size FROM store_pages WHERE path = ?", COOPERATIVE)
        gains = [[size, "\nIt also mends nets.\n"]]
        frame["save"]["writes"].append({"kind": "anchors", "page": COOPERATIVE, "base": [revision, sha256], "gains": gains})

    assert "revision" in save.save(edit=mended)
    assert save.meta("vault_store_entity_names") != names, "a derivation reads a stale index of names"


def test_a_save_keeps_what_the_rows_of_its_pages_said_before(saves: dict[str, Planned]) -> None:
    """A person would see a copy given out as the original, a change dated by a clock that once ran ahead, or a file that
    waits for ever while its queue says that it has just come."""
    note, unit = saves["note"], saves["unit"]
    note.fresh(("INSERT INTO store_projection_queue VALUES ('log.md', 3, 'write', NULL, ?)", LONG_AGO))
    revision = note.save()["revision"]
    assert note.sql("SELECT revision, queued_at FROM store_projection_queue WHERE path = 'log.md'") == [(revision, LONG_AGO)]
    late = "2090-01-01T00:00:00Z"
    unit.fresh(
        ("UPDATE store_canonicity SET derivation = 'derived', derived_from_sha256 = ?, derived_from_path = 'Sources/index.md', "
         "transform = 'invented' WHERE path = ?", "0" * 64, TIDE),
        ("INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at) SELECT revision, path, operation, "
         "origin, sha256, reason, ? FROM store_audit ORDER BY seq DESC LIMIT 1", late),
        ("INSERT INTO store_unit_referrer_reviews VALUES (?, 'Kelp survey#older', 'detached', 'Insights/Older name.md', 'older')", TIDE),
        ("INSERT INTO store_unit_anchor_requests(unit_ref, principal_key, principal_json, requested_at, next_attempt_at) "
         "VALUES ('an older reference', 'a', '{}', 1, 1)",),
    )
    landing = [["11111111-1111-4111-8111-111111111111", TIDE, "tide-gauge", None], ["an older reference"]]
    revision = unit.save(edit=lambda frame: frame["save"].update(landings=[landing]))["revision"]
    custody = "SELECT derivation, derived_from_sha256, revision FROM store_canonicity WHERE path = ?"
    assert unit.sql(custody, TIDE) == [("derived", "0" * 64, revision)]
    # As Python's `write.timestamp`: the time of this save, whatever the row before it says.
    assert unit.sql("SELECT DISTINCT unixepoch(at) FROM store_audit WHERE revision = ?", revision) == [(TURN_NS // 10**9,)]
    assert len(unit.sql("SELECT 1 FROM store_unit_aliases")) == 1
    for table in ("sensitivity_owed", "store_unit_referrer_reviews", "store_unit_anchor_requests"):
        assert unit.sql(f"SELECT * FROM {table}") == [], table  # noqa: S608
    assert len(unit.sql("SELECT DISTINCT value FROM graph_meta WHERE key IN ('generation', 'unit_links_generation')")) == 1


def test_a_save_is_made_in_a_store_that_keeps_the_history_of_shapes(saves: dict[str, Planned]) -> None:
    """Every save of a vault would go back to Python from the day on which its store gets schema 26."""
    note = saves["note"]
    note.fresh(_meta("schema_version", "26"))
    assert "revision" in note.save()


def test_a_save_beside_a_page_that_python_still_owes_is_made(saves: dict[str, Planned]) -> None:
    """Every save of a vault would go back to Python for as long as one page waits, whose rows no save here touches."""
    note = saves["note"]
    note.fresh(("INSERT INTO sensitivity_owed(key, cited) VALUES (?, 0)", COOPERATIVE), _meta(f"sensitivity_unread:{COOPERATIVE}", "1"))
    assert "revision" in note.save()
    assert note.sql("SELECT key FROM sensitivity_owed") == [(COOPERATIVE,)]
    assert note.meta(f"sensitivity_unread:{COOPERATIVE}") == "1"
    assert note.meta("sensitivity_name_rule") == "[3, 3, null]"


def test_a_save_keeps_the_outcomes_that_a_claim_can_still_ask_for(saves: dict[str, Planned]) -> None:
    """A save drops the outcomes and the replies of saves that are more than seven days old. One that drops them earlier
    takes the only proof that a call was saved, and a client that sends the call again after a night has it saved twice."""
    note, day = saves["note"], 86_400_000
    keys = {age: [f"{kind}{TURN_NS // 10**6 - age * day:012x}7abc8def012345678901" for kind in (save_settle.OUTCOME, save_settle.RESULT)]
            for age in (1, 6, 8)}
    note.fresh(*(("INSERT INTO store_meta(key, value) VALUES (?, 'saved')", key) for of_age in keys.values() for key in of_age),
               # Many later rows, for the newest outcomes stay whatever their age.
               ("INSERT INTO store_meta(rowid, key, value) SELECT max(rowid) + 9000, 'invented_filler', '' FROM store_meta",))
    assert "revision" in note.save()
    kept = {key for (key,) in note.sql("SELECT key FROM store_meta")}
    assert {age: [key in kept for key in of_age] for age, of_age in keys.items()} == {1: [True] * 2, 6: [True] * 2, 8: [False] * 2}


def test_a_save_derives_the_pages_that_rest_on_it(saves: dict[str, Planned]) -> None:
    """A person would open a page whose link to the new note stays dead, or whose scopes are those of an older text."""
    note, unit = saves["note"], saves["unit"]
    note.fresh(
        ("INSERT INTO graph_dependencies VALUES (?, 'kelp survey', 'Kelp survey', 1)", LINKED),
        ("DELETE FROM graph_edges WHERE source_path = ?", LINKED),
    )
    note.save()
    assert note.sql("SELECT 1 FROM graph_edges WHERE source_path = ? LIMIT 1", LINKED) == [(1,)]
    frame = TIDE.removesuffix(".md") + ".frames/first.md"
    unit.fresh(
        ("INSERT INTO store_pages(path, body, sha256, size, revision, mtime_ns) "
         "SELECT ?, body, sha256, size, revision, mtime_ns FROM store_pages WHERE path = ?", frame, TIDE),
        ("DELETE FROM page_scope_set WHERE path = ?", TIDE),
    )
    unit.save()
    assert (frame,) in unit.sql("SELECT path FROM scope_set_queue")


def test_the_journal_keeps_the_text_that_the_turn_replaced(saves: dict[str, Planned]) -> None:
    """The only other copy of a shared page's old text would be the one of a moment before, so a repair would bring back
    a page that lacks another writer's line."""
    save = saves["note"]
    save.fresh()

    def written() -> None:
        ((body,),) = save.sql("SELECT body FROM store_pages WHERE path = 'log.md'")
        body = body.replace(b"Append-only", b"Kept append-only")
        # As each writer does. The engine sees by the revision that its journal holds an older text.
        save.sql("UPDATE store_pages SET body = ?, sha256 = ?, size = ?, revision = revision + 1 WHERE path = 'log.md'",
                 body, hashlib.sha256(body).hexdigest(), len(body))

    assert "revision" in save.save("late", written)
    (journal,) = save.journal.iterdir()
    assert "Kept append-only" in journal.read_text(encoding="utf-8")


@EACH
def test_a_save_that_ends_at_any_moment_is_whole_or_not_there(saves: dict[str, Planned], name: str) -> None:
    """A person would find half a save, or a save that is there while its token says that it is not. The engine is killed at
    random moments of its life, and its disk is full at sizes up to the one that the store's log grows to. Every table is as
    before the save, or as after a save that nothing disturbed, and the same token then saves it exactly once."""
    save, token = saves[name], save_protocol.new_token()
    before = save.fresh()
    began = time.monotonic()
    assert "revision" in save.save(token=token)
    took, whole = time.monotonic() - began, save.tables()
    assert name != "row" or FOUND_BY <= set(_differ(before, whole)), "the row has no date, no link or no total"
    save.fresh()
    assert save.save("committed", token=token) == {"died": -signal.SIGKILL}
    needed = save.log.stat().st_size  # no close of the store has emptied the log
    chosen, ends = random.Random(20270311), Counter()

    def judged(end: str) -> None:
        after = save.tables()
        stands = after != before
        assert not stands or _differ(after, whole) == [], end
        ends[end, "whole" if stands else "nothing"] += 1
        said = save.save(token=token)
        for _late in range(4):  # a busy machine can use up the time of the turn, and such a save leaves nothing
            if stands or said != {"refused": "deadline"}:
                break
            assert _differ(save.tables(), before) == [], end
            said = save.save(token=token)
        # The engine asks for the request of a row before it plans the row.
        refused = {"refused": "args_unported" if name == "row" else "token_used"}
        assert said == refused if stands else "revision" in said, (end, said)
        assert _differ(save.tables(), whole) == [], end

    for _moment in range(60):
        save.fresh()
        engine = save.start("none", token)
        time.sleep(chosen.uniform(0, took))
        engine.kill()
        engine.wait()
        engine.answers.close()
        judged("killed")
    for room in range(40_000, needed + needed // 10, needed // 45):
        save.fresh()
        said = save.save(token=token, room=room)
        judged(said.get("refused", "saved"))
    assert ends["killed", "nothing"] and ends["killed", "whole"], ends
    assert ends["commit_unknown", "nothing"] > 5 and ends["saved", "whole"], ends


#: The tables where a trigger gives each new row, or the list of changes, a random value.
CHANCE = {"catalogue_changes", "meta", "store_meta", "unit_revisions"}


def _differ(left: dict[str, list[str]], right: dict[str, list[str]]) -> list[str]:
    """The tables of two stores that differ in more than what is random."""
    def seen(rows: list[str], table: str) -> object:
        return len(rows) if table in CHANCE else rows

    return [table for table in left.keys() | right.keys() if seen(left.get(table, []), table) != seen(right.get(table, []), table)]


#: Counts what the store holds of each save, from the store's own rows, and asks Python for the rest: whether the chains
#: of the records and of the receipts hold, whether each file is its page, and whether every page derives to its rows.
AUDIT = """
import hashlib, json, os, shutil, sqlite3, sys, tempfile
from contextlib import closing
from pathlib import Path
from evermatter import layout, lexstore
from evermatter.collection_store import chain, connection
from evermatter.governance import receipts
from evermatter.governance.principal import library_scope
from evermatter.vault_store import derive, verify

vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
layout.bind(vault)
marks = json.loads(Path(os.environ["MARKS"]).read_text())
# These hold the numbers and random values of each change. The time of a page is that of its save, or of its file.
UNLIKE = {"catalogue_changes", "catalogue_change_state", "unit_revisions", "store_meta", "graph_meta", "meta"}
with library_scope(), closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
    store.execute("BEGIN")  # one state of the store for every question, while Python goes on with its own work
    many = lambda sql: store.execute(sql).fetchall()
    if any(many(f"SELECT 1 FROM {table} LIMIT 1") for table in ("store_projection_queue", "store_derivation_queue")):
        print(json.dumps({"owed": True}))
        sys.exit()
    pages = many("SELECT path, body, sha256 FROM store_pages")
    kept = {path: (sha256, own or sha256) for path, sha256, own in many("SELECT path, sha256, canonical_sha256 FROM store_manifest")}
    digest = lambda body: hashlib.sha256(bytes(body)).hexdigest()
    rows = {table: list(map(str, many(f"SELECT * FROM {table}"))) for table in ("item_rows", "txns")}
    different, compared = [], 0
    with tempfile.TemporaryDirectory() as scratch:
        here, anew = (Path(scratch) / name for name in ("here.sqlite", "anew.sqlite"))
        with closing(sqlite3.connect(here)) as copy:
            store.backup(copy)
        shutil.copy(here, anew)
        with closing(sqlite3.connect(anew, isolation_level=None)) as copy:
            copy.execute("BEGIN")
            derive.rederive_pages(copy, vault, sorted(path for path, *_ in pages))
            copy.execute("UPDATE pages SET mtime_ns = 0")
            copy.execute("COMMIT")
        with closing(sqlite3.connect(here, isolation_level=None)) as copy:
            copy.execute("UPDATE pages SET mtime_ns = 0")
            copy.execute("ATTACH DATABASE ? AS expected", (str(anew),))
            tables = copy.execute("SELECT name, type FROM pragma_table_list WHERE schema = 'expected' "
                                  "AND type IN ('table', 'virtual') AND name NOT LIKE 'sqlite_%'").fetchall()
            for table, kind in tables:
                if table not in UNLIKE and (kind == "table" or table in lexstore.FULLTEXT_PARENT_TABLES):
                    compared += 1
                    found = verify._table_difference(copy, table, indexed=kind == "virtual", scope_lineage=False)
                    different += [str(found)] if found else []
    print(json.dumps({
        "compared": compared,
        "wrong": {name: found for name, found in {
            "integrity": [text for (text,) in many("PRAGMA integrity_check") if text != "ok"],
            "references": len(many("PRAGMA foreign_key_check")),
            "records": chain.verify_store_chain(store)[0] < 0,
            "receipts": receipts.verify_chain(vault)["issues"],
            "hashes": [path for path, body, sha256 in pages if digest(body) != sha256],
            "files": [path for path, _, sha256 in pages if not (vault / path).exists()
                      or (digest((vault / path).read_bytes()), sha256) != kept.get(path)],
            "derived": different,
        }.items() if found},
        "found": {mark: {
            **{table: sum(mark in row for row in held) for table, held in rows.items()},
            "pages": {path: count for path, body, _ in pages if (count := bytes(body).decode().count(mark))},
        } for mark in marks},
    }))
"""
#: The engine comes back at once after a kill, so that it saves between two of them. The manager starts it, and the worker,
#: a process of its own, sends the saves.
SOON = """
import os
if "EVERMATTER_LOG_DIR" in os.environ:
    from evermatter import read_engine_supervisor as supervisor, save_check, save_route
    save_route._OPEN = tuple(save_route.commands())  # the commands that a release still keeps in the service too
    save_route.not_ready = dict  # and the operations that the daily audit has no rule for
    save_check.BEHIND_SAVES = 1 << 30  # four callers send more saves in a moment than a person
    save_route._ACCEPTED.pop("manage_memory_file", None)  # and the kinds of change to a file that it still leaves to Python
    supervisor.ReadEngineSupervisor.__init__.__kwdefaults__.update(backoff_first=0.1, backoff_max=0.1, probe_seconds=0.5)
"""


class Callers:
    """Saves of several callers at once. Each one carries a mark of its own, which is its key too, and is sent again
    under that key until it is answered."""

    def __init__(self, service: Any, pages: list[str], record: str) -> None:
        self.service, self.pages, self.records = service, pages, [record]
        self.counts = {page: "at first" for page in pages}
        self.replaced: Counter[tuple[str, str]] = Counter()
        self.answers: dict[str, tuple[str, dict[str, Any]]] = {}
        self.guard = threading.Lock()

    def save(self, mark: str, chosen: random.Random) -> None:
        command = chosen.choice(["add_observation", "add_observation", "edit_note", "edit_note", "create_note", "add_record", "edit_record"])
        page, alone = chosen.choice(self.pages), {"unlinked_reason": "An invented remark stands alone."}
        with self.guard:
            count, record = self.counts[page], chosen.choice(self.records)
        reply = self._answer(mark, command, {
            "add_observation": {"note": page, "category": "finding", "text": f"The gauge said {mark}.", **alone},
            "edit_note": {"note": page, "action": "replace_text", "old_text": f"Tally {count}.", "new_text": f"Tally {mark}.",
                          "why": "A new count.", **alone},
            "create_note": {"title": f"Buoy {mark} sheet", "type": "insight", **alone,
                            "content": "See [[Pump care]].\n\n## Observations\n\n- [finding] The buoy floats.\n"},
            "add_record": {"collection": "Invented moorings", "why": "A round.", "item": {"buoy": mark, "tons": 3}},
            "edit_record": {"collection": "Invented moorings", "record": record, "changes": {"tons": chosen.randint(10, 10_000_000)},
                            "why": f"Miscounted {mark}."},
        }[command])
        with self.guard:
            self.answers[mark] = command, reply
            if "error" not in reply and command == "edit_note":
                self.replaced[page, count] += 1
                self.counts[page] = mark
            if "error" not in reply and command == "add_record":
                self.records.append(reply["id"])

    def _answer(self, mark: str, command: str, arguments: dict[str, Any]) -> dict[str, Any]:
        until, last = time.monotonic() + 60, None
        while time.monotonic() < until:
            try:
                last = self.service.mcp(command, arguments, self.service.owner, key=mark)
            except Exception as error:  # noqa: BLE001 - the worker or its answer went away, so the caller asks again
                last = {"error": {"retryable": True, "code": repr(error)}}
            error = last.get("error", {})
            if not error.get("retryable") and "after_s" not in (error.get("retry") or {}):
                return last
            time.sleep(0.2)
        raise AssertionError(f"{command} {mark} was never answered: {last}")

    def wrong(self, found: dict[str, Any]) -> list[Any]:
        """The saves that the store does not hold as they were answered."""
        bad: list[Any] = [("a lost update", *text) for text, times in self.replaced.items() if times > 1]
        for mark, (command, reply) in self.answers.items():
            held = found[mark]
            live = {path: count for path, count in held["pages"].items() if path in self.pages or f"{mark} sheet" in path}
            if "error" in reply:
                fits = not held["pages"] and not held["item_rows"] and not held["txns"]
            elif command == "add_observation":
                fits = list(live.values()) == [1]
            elif command == "create_note":
                fits = len(live) == 1 and sum(f"{mark} sheet" in path for path in live) == 1
            elif command == "edit_note":
                fits = bool(held["pages"]) and sum(live.values()) == (mark in self.counts.values())
            else:  # the row carries the mark of the one that added it, and the change of a row its reason
                fits = held["item_rows" if command == "add_record" else "txns"] == 1
            if not fits:
                bad.append((mark, command, reply, held))
        return bad


def _made(service: Any) -> Counter[tuple[str, str]]:
    """How many saves of each command that is on the engine made (core), and how many it gave back (python)."""
    made: Counter[tuple[str, str]] = Counter()
    for entry in service.get("/metrics.json").json()["counters"]:
        if entry["name"] == save_route.SAVES_METRIC:
            made[entry["labels"]["command"], entry["labels"]["by"]] += entry["value"]
    return made


def _least(made: Counter[tuple[str, str]]) -> int:
    """The saves of the writer that made fewer of them."""
    return min(sum(count for (_command, by), count in made.items() if by == writer) for writer in ("core", "python"))


#: The saves that still wait in the queue, and the text of each page in the store, which is ahead of the files.
SETTLED = """
import json, os
from contextlib import closing
from pathlib import Path
from evermatter import write_intake
from evermatter.collection_store import connection
from evermatter.governance.principal import library_scope
vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
with closing(write_intake.connect(vault, mode="read")) as queue:
    waiting = queue.execute("SELECT count(*) FROM intake WHERE state IN ('queued', 'applying')").fetchone()[0]
with library_scope(), closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
    print(json.dumps([waiting, {path: bytes(body).decode() for path, body in store.execute("SELECT path, body FROM store_pages")}]))
"""


@pytest.mark.parametrize("writer", ["on", "off"])
def test_a_save_that_is_sent_again_behind_a_queue_is_still_one_save(built_engine, tmp_path, writer: str) -> None:  # noqa: F811
    """A person would read the same remark twice on the page. The client has its answer that the remark is saved, and sends
    the same call with the same key again while another save waits in the queue. ``Admission._run_in_flight`` must ask
    whether the key already has a save before it queues the call as a new one, with the engine and without it."""
    on = {f"{save_route.SETTING_PREFIX}{command.upper()}": writer for command in save_route.commands()}
    with store_mode_service(tmp_path / "service", built_engine, layout="root") as service:
        service.running(**on, EVERMATTER_SAVE_AUDIT="on", EVERMATTER_BUSY_INTAKE_AFTER_SECONDS="2")
        service.owner = service.token()
        winch, pump = (created(service, f"{name} care", f"The invented {name.lower()} is green.")["path"] for name in ("Winch", "Pump"))

        def remark(page: str, text: str, key: str) -> dict[str, Any]:
            return service.mcp("add_observation", {"note": page, "category": "finding", "text": text,
                                                   "unlinked_reason": "An invented remark stands alone."}, service.owner, key=key)

        assert "error" not in remark(winch, "The invented gauge said nine.", "gauge-nine")
        assert remark(winch, "The invented gauge said nine.", "gauge-nine")["replayed"]
        leases = Path(service.environment["EVERMATTER_WRITER_LEASE_STATE_DIR"])
        with VaultMutationCoordinator(leases, service.root / "vault").lock_path.open("rb+") as boundary:
            fcntl.flock(boundary, fcntl.LOCK_EX)
            assert remark(pump, "The invented pump waits.", "pump-waits").get("state") == "queued"
            remark(winch, "The invented gauge said nine.", "gauge-nine")
        service.until(lambda: service.run(SETTLED)[0] == 0, 120)
        _waiting, texts = service.run(SETTLED)
        assert (texts[pump].count("The invented pump waits."), texts[winch].count("The invented gauge said nine.")) == (1, 1)


def test_two_writers_and_an_engine_that_dies_leave_each_save_once(built_engine, tmp_path) -> None:  # noqa: F811
    """A person would find a save lost, made twice, or half there, or an answer that says otherwise. Python makes the saves
    of two of the commands, the engine those of the others, both at once, and the engine is killed at random moments.
    ``SAVES_SECONDS``, ``SAVES_SEED`` and ``SAVES_LAYOUT`` (root or nested) make another run of it."""
    asked = {name: os.environ.get(f"SAVES_{name}", usual) for name, usual in (("SEED", "7"), ("LAYOUT", "root"), ("SECONDS", "12"))}
    chosen, kills, over = random.Random(int(asked["SEED"])), [], threading.Event()
    on = {f"{save_route.SETTING_PREFIX}{command.upper()}": "on" for command in save_route.commands()}
    with store_mode_service(tmp_path / "service", built_engine, layout=asked["LAYOUT"]) as service:
        packages = next((service.root / "release").glob("lib/python*/site-packages"))
        (packages / "engine_soon.py").write_text(SOON)
        (packages / "z_engine_soon.pth").write_text("import engine_soon\n")
        # A caller waits for its save, in place of an answer that it is queued.
        service.running(**on, EVERMATTER_SAVE_AUDIT="on", EVERMATTER_BUSY_INTAKE_AFTER_SECONDS="600")
        service.owner = service.token()
        service.environment["MARKS"] = str(tmp_path / "marks.json")
        pages = [created(service, f"{name} care", f"The invented {name.lower()} is green. Tally at first.")["path"]
                 for name in ("Winch", "Pump", "Tiller")]
        first = service.mcp("add_record", {"collection": "Invented moorings", "why": "The first round.",
                                           "item": {"buoy": "first", "tons": 1}, "new_collection": {"natural_key": ["buoy"]}}, service.owner)
        callers = Callers(service, pages, first["id"])
        pythons = {*chosen.sample(["add_observation", "edit_note", "add_record"], 1), "create_note"}
        subprocess.run([service.python, "-m", "evermatter", "save-core", "off", *pythons],
                       env=service.environment, check=True, capture_output=True)
        _switched_back(service, *pythons)
        moments, before = random.Random(chosen.random()), _made(service)

        def told() -> Counter[tuple[str, str]]:
            """The saves since then. The service counts none of a command that is off, so the answers do."""
            with callers.guard:
                return _made(service) - before + Counter(
                    (command, "python") for command, reply in callers.answers.values() if command in pythons and "error" not in reply)

        def killing() -> None:
            while not over.wait(moments.uniform(0.4, 3)):
                try:
                    os.kill(service.pid("engine"), signal.SIGKILL)
                    kills.append(time.monotonic())
                except (OSError, KeyError, TypeError, ValueError):
                    continue  # it has not come back yet

        until = time.monotonic() + float(asked["SECONDS"])
        killer = threading.Thread(target=killing)
        killer.start()
        try:
            with ThreadPoolExecutor(4) as pool:
                number, sent = 0, []
                # A busy machine makes the engine give more saves back, and both make fewer: the run goes on until each has some.
                while (time.monotonic() < until
                       or _least(told()) < 5 and time.monotonic() < until + 15):
                    number += 1
                    sent.append(pool.submit(callers.save, f"zq{number}z", random.Random(chosen.random())))
                    while sum(not job.done() for job in sent) >= 4:
                        time.sleep(0.01)
                for job in sent:
                    job.result()
        finally:
            over.set()
            killer.join()
        made = told()
        Path(service.environment["MARKS"]).write_text(json.dumps(sorted(callers.answers)))
        found, until = {"owed": True}, time.monotonic() + 60
        while "owed" in found and time.monotonic() < until:
            found = service.run(AUDIT)
        assert "owed" not in found, "the service left work"
        saved = sum("error" not in reply for _command, reply in callers.answers.values())
        print({**asked, "calls": number, "saved": saved, "kills": len(kills), "made": sorted(made.items()), "compared": found["compared"]})
        assert found["wrong"] == {}
        assert callers.wrong(found["found"]) == []
        answered = {command for command, reply in callers.answers.values() if "error" not in reply}
        assert answered <= {command for command, _by in made}, "the service kept a command that is on to itself"
        assert _least(made) > 3 and kills and saved > 10 and found["compared"] > 50, "it compared nothing"
