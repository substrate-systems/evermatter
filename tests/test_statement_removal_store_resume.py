"""A removal in the record store that stops anywhere is finished by a second run, in the same state.

The clock and the transition ids are fixed, so that two stores can be compared by the bytes of every table.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import sqlite3
from contextlib import closing, contextmanager
from types import SimpleNamespace

import pytest
from statement_store_marks import every
from test_collection_store_history import _import_history
from test_collection_store_removals import add, change, cold, create, retract, revise
from test_collection_store_writer import CID, KEY, OTHER
from test_statement_removal_store import WORDS, opened, places, refused_write, settled

from evermatter import record_history, records, vault
from evermatter.collection_store import conversion, replica, views
from evermatter.collection_store import writer as writer_module
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope
from evermatter.statement_removal import compaction, store, store_history
from evermatter.statement_removal.progress import Progress
from evermatter.statement_removal.wordings import Wordings

#: What a publication of the copy draws at random or counts for itself; none of it describes a row or an event.
PUBLICATION = ("replica", "published")
DRAWN = re.compile(r'"(token|publication_id)":"[0-9a-f-]+"')
PARTS = 4


class Clock(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 3, 4, 5, 6, 7, tzinfo=tz)


class Stopped(Exception):
    """The program ends here."""


@pytest.fixture
def fixed(monkeypatch):
    """The same clock and, at the same place of the history, the same transition id in every store."""
    monkeypatch.setattr(writer_module, "dt", SimpleNamespace(**{**vars(dt), "datetime": Clock}))
    monkeypatch.setattr(store, "uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex="0" * 32)))

    def use(writer):
        monkeypatch.setattr(records, "_transition_id", lambda: "{:024x}".format(
            writer.connection.execute("SELECT count(*) FROM txns").fetchone()[0] + 1000))

    return use


def tables(writer):
    """Every row of every table of the store, and every file that the store wrote into the memory."""
    conn, found = writer.connection, {}
    for name, in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'"):
        rows = [row for row in conn.execute(f'SELECT * FROM "{name}"')
                if name != "store_meta" or not any(word in row[0] for word in PUBLICATION)]
        found[name] = sorted(DRAWN.sub("", repr(row)) for row in rows)
    for file in sorted((writer.root / "Knowledge Base").rglob("*")):
        if file.is_file() and "_Collections/collections.sqlite" not in file.as_posix():
            found[file.relative_to(writer.root).as_posix()] = file.read_bytes()
    folder = conversion.archive_folder(writer.root, CID, 0).parent
    for file in sorted(folder.rglob("*")):
        if file.is_file():
            found[file.relative_to(folder).as_posix()] = file.read_bytes()
    return found


def full(writer):
    """Current, earlier and retracted rows, two descriptions, a held write and an archived file."""
    create(writer, "summary")
    add(writer, f"{WORDS} at noon", body=f"{WORDS}. Quiet.\n", why=WORDS)
    change(writer, f"{WORDS} at night")
    add(writer, "Third", OTHER, body=f"{WORDS}.\n")
    retract(writer, OTHER)
    revise(writer, "title: Work", f"title: {WORDS}")
    revise(writer, f"title: {WORDS}", f"title: Work of {WORDS}")
    refused_write(writer, title="here", count=f"{WORDS} there")
    page = writer.root / "Knowledge Base/Records/Work/Old.md"
    page.write_text(f"---\ntitle: {WORDS}\n---\n\n{WORDS}. Quiet.\n")
    conversion._archive(writer.root, CID, {"txn_id": 7, "files": {
        "Knowledge Base/Records/Work/Old.md": conversion._sha(page.read_bytes())}})
    page.unlink()
    settled(writer)


def imported(tmp_path):
    def build(writer):
        _import_history(tmp_path, writer)
        settled(writer)

    return build


@contextmanager
def stopping(monkeypatch, at, count):
    """End the program at the ``at``-th moment around a write, a commit, a saved note or a file."""
    def moment():
        count.append(None)
        if len(count) == at:
            raise Stopped

    def around(owner, name):
        real = getattr(owner, name)

        def stepped(*arguments, **options):
            moment()
            result = real(*arguments, **options)
            moment()
            return result

        patch.setattr(owner, name, stepped)

    with monkeypatch.context() as patch:
        for owner, name in ((store_history, "replace_row"), (conversion, "_durable"), (vault, "batch_atomic_write"),
                            (compaction, "compact"), (replica, "publish_replica"), (views, "drain_pending"),
                            (CollectionWriter, "_insert_txn")):
            around(owner, name)
        mutation = CollectionWriter._mutation

        @contextmanager
        def committed(self, **options):
            with mutation(self, **options) as prepared:
                yield prepared
            moment()

        patch.setattr(CollectionWriter, "_mutation", committed)
        yield moment


def finished(writer, marks, words, saved, moment=lambda: None):
    """One run of the removal, with its notes on disk as a caller keeps them."""
    def save(state):
        moment()
        saved[:] = [json.dumps(state)]
        moment()

    return store.remove(writer, CID, marks, Wordings((words,)), authority_check=lambda: True,
                        progress=Progress(json.loads(saved[0]) if saved else {}, save))


@pytest.mark.parametrize("part", range(PARTS))
@pytest.mark.parametrize("kind", ["written", "imported"])
def test_a_stop_at_any_moment_and_a_second_run_end_the_same(tmp_path, monkeypatch, fixed, kind, part):
    words = WORDS if kind == "written" else "First"
    root, template = tmp_path / "vault", tmp_path / "template"
    (root / "Knowledge Base").mkdir(parents=True)
    (root / "Knowledge Base/log.md").write_text("# Existing log\n")
    state = store_folder(root)
    with opened(root) as handle, library_scope():
        writer = CollectionWriter(root, handle)
        fixed(writer)
        (full if kind == "written" else imported(tmp_path))(writer)
        marks = every(writer, CID, words)
        assert places(writer, words)
    for number, folder in enumerate((root, state)):
        shutil.copytree(folder, template / str(number))

    def again():
        for number, folder in enumerate((root, state)):
            shutil.rmtree(folder)
            shutil.copytree(template / str(number), folder)

    def run(saved, moment=lambda: None):
        with opened(root) as handle, library_scope():
            writer = CollectionWriter(root, handle)
            fixed(writer)
            report = finished(writer, marks, words, saved, moment)
            cold(writer.connection)
            left = [place for place in places(writer, words) if not place.endswith("log.md")]
            return tables(writer), report.as_dict(), left

    again()
    count = []
    with stopping(monkeypatch, 0, count) as moment:
        expected = run([], moment)
    assert expected[2] == [] and not expected[1]["waiting"] and len(count) > 30
    for at in range(1 + part, len(count) + 1, PARTS):
        again()
        saved, reached = [], []
        with pytest.raises(Stopped), stopping(monkeypatch, at, reached) as moment:
            run(saved, moment)
        state_, report, left = run(saved)
        assert left == [], at
        assert report == expected[1], at
        assert {name for name in expected[0] if state_.get(name) != expected[0][name]} == set(), at
        assert state_.keys() == expected[0].keys(), at


def store_folder(root):
    from evermatter.collection_store import connection

    return connection.store_path(root).parent


def test_the_notes_of_a_removal_and_a_finished_run_hold_no_words(tmp_path, fixed):
    root = tmp_path / "vault"
    (root / "Knowledge Base").mkdir(parents=True)
    (root / "Knowledge Base/log.md").write_text("# Existing log\n")
    with opened(root) as handle, library_scope():
        writer = CollectionWriter(root, handle)
        fixed(writer)
        full(writer)
        marks, saved, states = every(writer, CID, WORDS), [], []
        finished(writer, marks, WORDS, saved, lambda: states.extend(saved))
        assert states and not any(WORDS in state or "Work/Old.md" in state for state in (*states, *saved))
        before, head = tables(writer), writer.connection.execute("SELECT count(*) FROM txns").fetchone()
        assert finished(writer, marks, WORDS, saved).done
        assert tables(writer) == before and writer.connection.execute("SELECT count(*) FROM txns").fetchone() == head


def test_the_kept_earlier_row_is_a_file_of_its_own(tmp_path, fixed):
    """The stops above cover such a file only while the import keeps one."""
    root = tmp_path / "vault"
    (root / "Knowledge Base").mkdir(parents=True)
    with opened(root) as handle, library_scope():
        writer = CollectionWriter(root, handle)
        _import_history(tmp_path, writer)
        assert list((root / record_history.history_root() / CID / KEY).glob("*.json"))
        with closing(sqlite3.connect(handle.path)) as conn:
            assert conn.execute("SELECT count(*) FROM txns WHERE legacy_event_json IS NOT NULL").fetchone()[0] == 3
