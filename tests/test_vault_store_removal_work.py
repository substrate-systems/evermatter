"""After its commit, a removal clears every place that held the Source (OpenSpec remove-saved-source, D3, D4 and D6).

The vault is the migration suite's generated vault. A Source is saved into it by the product, its indexes are built in
file mode, and the vault then moves to store mode, so the files that the move leaves behind hold the Source too.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
import time
from contextlib import closing

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_pooled_export_fixity import _pool
from test_vault_store_embeddings import catch_up, install_encoder
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import writer  # noqa: F401
from test_vault_store_removal import project, save, sha
from test_vault_store_write_path import revision, served, store_rows  # noqa: F401

from evermatter import (
    add,
    context_catalogue,
    embeddings,
    kbdir,
    lexstore,
    logging_config,
    memory_refs,
    original_pool,
    save_audit,
    save_settle,
    schema,
    sidecar_store,
    source_corrections,
    state_paths,
    working_set_index,
    writer_lease,
)
from evermatter.vault_store import derivation, held, importer, places, removal, removal_work

#: Words that no other page holds. The title is in names that stay, so it is not one of them.
WORDS = ("zqwumbat", "zqwdahlia", "zqwreason", "zqwaddress", "zqwtag")
BODY = "# Harbour notes\n\nThe zqwumbat reads low at dawn.\n\n- [claim] The zqwdahlia opens late. ^late\n"
PDF = b"%PDF-1.4 zqworiginal bytes"
SOURCE = "Knowledge Base/Sources/Articles/2026-01-02-harbour-notes.md"
ORIGINAL = "Knowledge Base/Sources/Articles/harbour-notes.pdf"
CITING = "Knowledge Base/Notes/Harbour review.md"


@pytest.fixture
def stored(vault, monkeypatch):  # noqa: F811
    """The vault in store mode, with a Source that was saved before the move."""
    install_encoder(monkeypatch)
    result = add.add(
        vault, schema.load_source_schema(vault), content=BODY, title="Harbour notes", source_type="article",
        url="https://example.org/zqwaddress", tags=["zqwtag"], why_captured="zqwreason", today=dt.date(2026, 1, 2),
    )
    (vault / ORIGINAL).parent.mkdir(parents=True, exist_ok=True)
    (vault / ORIGINAL).write_bytes(PDF)
    (vault / CITING).parent.mkdir(parents=True, exist_ok=True)
    (vault / CITING).write_text(f"---\ntitle: Harbour review\ntype: note\n---\n# Harbour review\n\nSee [[{result.path}]].\n")
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    assert result.path == SOURCE
    return vault


def settle(root, writer):  # noqa: F811
    """Let each owner of an index bring it up to date, as the service does between turns."""
    derivation.drain(root.resolve(), writer)
    project(root, writer)
    catch_up(root)
    working_set_index.WorkingSetIndex(root).rebuild()
    context_catalogue.ContextCatalogue(root).rebuild()


def remove(root, *, originals=True):
    ((raw, identity),) = store_rows(root, "SELECT p.body, i.exomem_id FROM store_pages p JOIN identities i USING (path) "
                                    "WHERE p.path = ?", SOURCE)
    return removal.remove(root, removal.Confirmed(
        reference=f"evermatter://memory/{identity}", pages={SOURCE: sha(raw)},
        originals={ORIGINAL: sha(PDF)} if originals else {}, addresses=("https://example.org/zqwaddress",),
    ))


def work(root, writer, *, passes=3):  # noqa: F811
    """Passes of the worker, with the owners of the indexes at work in between."""
    worker = removal_work.Worker(root, run=lambda unit: unit(writer))
    for _ in range(passes):
        left = worker.run_pass(retry_now=True)
        if not left:
            break
        derivation.drain(root.resolve(), writer)
        project(root, writer)
    return marker_of(root)


def marker_of(root):
    with removal.reader(root) as conn:
        return removal.markers(conn)[-1]


def holding(root, words=WORDS):
    """Each file of the vault and of its state folder whose bytes hold one of the words."""
    return {
        path.relative_to(folder).as_posix(): [word for word in words if word.encode() in raw]
        for folder in (root, state_paths.vault_state_dir(root)) for path in folder.rglob("*") if path.is_file()
        for raw in (path.read_bytes().lower(),) if any(word.encode() in raw for word in words)
    }


def test_no_byte_of_the_source_is_left(stored, served, writer):  # noqa: F811
    """Defect: a word of the Source stays readable in a free page, a full-text index, a log or a file of file mode."""
    settle(stored, writer)
    assert holding(stored).keys() > {".lexical.sqlite", ".graph.sqlite", ".embeddings.sqlite", "collections.sqlite"}
    remove(stored)

    marker = work(stored, writer)

    assert holding(stored) == {}
    assert marker.state == removal.REMOVED, marker.work


def test_a_save_of_the_core_goes_with_its_journal_its_outcome_and_its_result(stored, served, writer):  # noqa: F811
    """Defect: a journal keeps the text that its save replaced, or the daily audit reports a save without its journal."""
    settle(stored, writer)
    now = f"{int(time.time() * 1000):012x}"
    ours, held, told, other, running = (at + end * 20 for at, end in zip(["019b00000000"] * 4 + [now], "abcde", strict=True))
    journals = save_audit.journals_of(stored)
    (journals / "held").mkdir(parents=True)
    page = json.dumps({"path": SOURCE, "raw": "zqwumbat"})
    for name, line in ((ours, page), (f"held/{held}", page), (told, "{}"), (other, '{"path": "Another.md"}'), (running, page)):
        (journals / f"{name}.jsonl").write_text(line + "\n")
    with writer.handle.transaction(collection_free=True) as tx:
        tx.executemany("INSERT INTO store_meta(key, value) VALUES (?, ?)", [
            (kind + token, value) for token in (ours, held, told, other)
            for kind, value in ((save_settle.OUTCOME, save_settle.SAVED),
                                (save_settle.RESULT, page if token == told else save_settle.BY_PYTHON))])
    remove(stored)

    # The save that still runs can write its text again, so the removal waits for its end.
    assert work(stored, writer).state != removal.REMOVED
    left = {path.stem for path in journals.rglob("*.jsonl")}
    assert left == {other, running}
    assert {key for (key,) in store_rows(stored, "SELECT key FROM store_meta WHERE key GLOB 'core.*'")} == {
        save_settle.OUTCOME + other, save_settle.RESULT + other}

    with writer.handle.transaction(collection_free=True) as tx:
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (save_settle.OUTCOME + running, save_settle.SAVED))
    assert work(stored, writer).state == removal.REMOVED
    assert {path.stem for path in journals.rglob("*.jsonl")} == {other}


def left_of(root, marker):
    with removal.reader(root) as conn:
        return [place.label for place in removal_work.places_of(root, conn, marker) if place.state != removal_work.REMOVED]


class Stopped(BaseException):
    """The service stopped: no handler of the worker sees it, as no handler sees a killed process."""


def test_a_stop_after_any_unit_is_finished_by_a_later_start(stored, served, writer):  # noqa: F811
    """Defect: a stop between two units leaves the next start with work that it cannot repeat, or that it never sees."""
    settle(stored, writer)
    remove(stored)
    derivation.drain(stored.resolve(), writer)
    project(stored, writer)

    for units in range(1, 100):
        left = iter(range(units))

        def run(unit, left=left):
            unit(writer)
            if next(left, None) is None:
                raise Stopped

        try:
            if not removal_work.Worker(stored, run=run).run_pass(retry_now=True):
                break
        except Stopped:
            pass
        derivation.drain(stored.resolve(), writer)
        project(stored, writer)

    assert units > 5  # each earlier start stopped at another unit
    assert marker_of(stored).state == removal.REMOVED
    assert holding(stored) == {}


def test_an_original_in_the_pool_goes_with_the_last_source_that_holds_it(stored, served, writer, monkeypatch):  # noqa: F811
    """Defect: the pool holds one file for equal bytes, and the removal of one Source deletes it for both. Or the file
    stays after the last one. Or no reply says that the bytes stay."""
    twin = "Knowledge Base/Sources/Articles/harbour-twin.pdf"
    settle(stored, writer)
    (stored / twin).write_bytes(PDF)
    save(writer, binaries=((twin, PDF),))
    for rel in (ORIGINAL, twin):
        _pool(stored, monkeypatch, stored / rel)
    shared = original_pool.object_path(stored, sha(PDF))
    remove(stored)

    first = work(stored, writer)
    assert first.state == removal.REMOVED
    assert shared.read_bytes() == PDF
    assert [entry["at"] for entry in first.work["stays"]] == [sha(PDF)]
    assert left_of(stored, first) == [f"a file of the Source, which {twin} also keeps"]

    removal.remove(stored, removal.Confirmed(
        reference="evermatter://memory/6d5f0a57-9e2e-4a0e-8a53-0f7b1f0f7a11", pages={}, originals={twin: sha(PDF)}))
    assert work(stored, writer).state == removal.REMOVED
    assert not shared.exists()
    assert left_of(stored, first) == []


def test_a_file_that_is_saved_again_before_the_work_keeps_its_bytes(stored, served, writer):  # noqa: F811
    """Defect: the work deletes the original by its path or its digest, which a new save of the same file holds again."""
    settle(stored, writer)
    remove(stored)
    (stored / ORIGINAL).write_bytes(PDF)
    save(writer, binaries=((ORIGINAL, PDF),))

    marker = work(stored, writer)

    assert marker.state == removal.REMOVED and (stored / ORIGINAL).read_bytes() == PDF
    assert holding(stored) == {}


def test_the_other_pages_keep_their_rows_and_their_place_in_a_search(stored, served, writer):  # noqa: F811
    """Defect: the store is rebuilt without the Source, and the rows of every other page get new numbers."""
    def others():
        rows = [row for row in store_rows(stored, "SELECT rowid, path FROM store_pages ORDER BY rowid") if row[1] != SOURCE]
        # The list pages name each page, so they change with the Source and may change their place.
        found = [hit[0] for hit in lexstore.search_bm25(stored, "harbour review lighthouse", 20)
                 if hit[0] != SOURCE and not hit[0].endswith(("/index.md", "/log.md"))]
        return rows, found

    settle(stored, writer)
    before = others()
    assert before[0] and before[1]
    remove(stored)

    assert work(stored, writer).state == removal.REMOVED

    assert others() == before


def test_a_page_whose_index_work_fails_keeps_the_removal_open_and_says_so(stored, served, writer, monkeypatch):  # noqa: F811
    """Defect: the search index is written again while a failed entry still holds the old words, and the reply says
    that they are gone."""
    settle(stored, writer)
    remove(stored)

    with monkeypatch.context() as broken:
        broken.setattr(derivation.derive, "derive_paths", raising)
        marker = work(stored, writer)

    state, reason = marker.work["places"]["store"]
    assert (marker.state, state) == (removal.PURGING, removal_work.REMAINING)
    assert "failed" in reason
    with writer.handle.transaction(collection_free=True) as tx:
        tx.execute("UPDATE store_derivation_queue SET retry_at = NULL")
    assert work(stored, writer).state == removal.REMOVED
    assert holding(stored) == {}


def test_an_index_that_cannot_be_read_is_unknown_and_holds_up_no_other_place(stored, served, writer):  # noqa: F811
    """Defect: a file that SQLite cannot open counts as clear, or it stops the work at every place after it."""
    settle(stored, writer)
    index = state_paths.vault_state_dir(stored) / ".graph.sqlite"
    whole = index.read_bytes()
    remove(stored)
    index.write_bytes(b"zqwumbat, and no database at all. " * 200)

    marker = work(stored, writer)

    state, reason = marker.work["places"].pop(index.name)
    assert (marker.state, state) == (removal.PURGING, removal_work.UNKNOWN) and "the check failed" in reason
    assert {place[0] for place in marker.work["places"].values()} == {removal_work.REMOVED}
    assert holding(stored).keys() == {index.name}

    index.write_bytes(whole)

    assert work(stored, writer).state == removal.REMOVED
    assert holding(stored) == {}


def test_a_reader_that_holds_a_log_keeps_its_file_open(stored, served, writer, monkeypatch):  # noqa: F811
    """Defect: the old pages stay in a file's log because a reader was open, and the place counts as clear."""
    monkeypatch.setattr(removal_work, "FILE_WAIT_MS", 50)
    settle(stored, writer)
    with closing(sqlite3.connect(context_catalogue.sidecar_path(stored))) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        remove(stored)
        marker = work(stored, writer)
        assert marker.state == removal.PURGING
        assert marker.work["places"][".context-catalogue.sqlite"][0] == removal_work.REMAINING

    assert work(stored, writer).state == removal.REMOVED
    assert holding(stored) == {}


def test_a_new_page_at_the_removed_path_keeps_all_that_is_its_own(stored, served, writer):  # noqa: F811
    """Defect: the work finds its rows by path, so a page that the owner saves there meanwhile loses its file, its
    search rows or its identity."""
    settle(stored, writer)
    remove(stored)
    raw = b"---\ntitle: Harbour notes\ntype: source\nexomem_id: 0d9f4f5e-5d0e-4c39-8d7c-3a1c4c1f2a77\n---\n" \
          b"# Harbour notes\n\nThe corriwink opens early.\n\n- [claim] The corriwink opens early. ^early\n"
    save(writer, (SOURCE, raw))
    settle(stored, writer)

    assert work(stored, writer).state == removal.REMOVED

    assert holding(stored) == {}
    assert (stored / SOURCE).read_bytes() == raw
    assert store_rows(stored, "SELECT exomem_id FROM identities WHERE path = ?", SOURCE) == [
        ("0d9f4f5e-5d0e-4c39-8d7c-3a1c4c1f2a77",)]
    assert store_rows(stored, "SELECT COUNT(*) FROM semantic_units WHERE parent_path = ?", SOURCE) == [(1,)]
    for _ in range(2):  # the vectors of a page that stays are owed, which a turn with nothing newer makes good
        catch_up(stored)
    with closing(embeddings.get_embedding_index(stored)._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM chunks WHERE file_path = ?", (SOURCE,)).fetchone()[0] > 0


def test_a_file_that_the_owner_puts_at_a_removed_path_becomes_a_page(stored, served, writer):  # noqa: F811
    """Defect: the file lies there before the old one was deleted, so the store holds it as an edit of a page that is
    gone, the queued deletion waits behind it, and the removal never ends."""
    settle(stored, writer)
    remove(stored)
    raw = b"---\ntitle: Harbour notes\ntype: source\nexomem_id: 0d9f4f5e-5d0e-4c39-8d7c-3a1c4c1f2a77\n---\n# Harbour notes\n"
    (stored / SOURCE).write_bytes(raw)
    files = importer.Importer(stored, run=lambda unit: unit(writer))
    files.import_paths([SOURCE])

    assert work(stored, writer).state == removal.REMOVED

    assert held.list_held(stored) == []
    files.import_paths([SOURCE])
    assert (stored / SOURCE).read_bytes() == raw
    assert store_rows(stored, "SELECT body FROM store_pages WHERE path = ?", SOURCE) == [(raw,)]
    assert not marker_of(stored).returned


def test_the_graph_s_record_of_past_saves_stays(stored, served, writer):  # noqa: F811
    """Defect: a save that waits reads the record as the proof of its own commit, so a removal that empties the record
    with the graph makes that save look lost."""
    folder = state_paths.vault_state_dir(stored)

    def record():
        with closing(sqlite3.connect(folder / ".graph.sqlite")) as conn:
            tables = [name for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'graph\\_sync\\_%' ESCAPE '\\'")]
            rows = {name: conn.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall() for name in tables}  # noqa: S608
        files = {path.name: path.read_bytes() for pattern in (".graph-sync*.json", ".graph-commit-receipts/*")
                 for path in folder.glob(pattern)}
        return rows, files

    (folder / ".graph-commit-receipts").mkdir(exist_ok=True)
    (folder / ".graph-commit-receipts" / "0f.json").write_text(json.dumps({"token": "0f", "paths": [SOURCE]}))
    with closing(sqlite3.connect(folder / ".graph.sqlite")) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS graph_sync_state (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO graph_sync_state VALUES ('a save that waits', '0f')")
    settle(stored, writer)
    before = record()
    remove(stored)

    assert work(stored, writer).state == removal.REMOVED

    assert record() == before
    assert holding(stored) == {}


@pytest.fixture
def service_logs(tmp_path, monkeypatch):
    """The service's own log folder, which lies outside the vault and its state folder, with each line written."""
    folder = tmp_path / "service-logs"
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(folder))
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    logging_config.configure_logging(folder, level=logging.DEBUG)
    yield folder
    for handler in [handler for handler in root.handlers if handler not in handlers]:
        root.removeHandler(handler)
        handler.close()
    for handler in [handler for handler in handlers if handler not in root.handlers]:
        root.addHandler(handler)
    root.setLevel(level)


def test_the_service_s_own_logs_never_hold_the_text(stored, served, writer, service_logs, monkeypatch):  # noqa: F811
    """Defect: a save, an index or the removal itself writes the text to a log that lies outside the state folder, where
    no step of the removal looks."""
    save(writer, (SOURCE, (stored / SOURCE).read_bytes().replace(b"reads low", b"reads high")))
    settle(stored, writer)
    with monkeypatch.context() as broken:
        broken.setattr(derivation.derive, "derive_paths", raising)
        remove(stored)
        work(stored, writer)
    with writer.handle.transaction(collection_free=True) as tx:
        tx.execute("UPDATE store_derivation_queue SET retry_at = NULL")
    assert work(stored, writer).state == removal.REMOVED
    for handler in logging.getLogger().handlers:
        handler.flush()

    text = b"".join(path.read_bytes() for path in service_logs.rglob("*") if path.is_file()).lower()
    assert text and not [word for word in WORDS if word.encode() in text]


def raising(*_args, **_kwargs):
    raise sqlite3.DatabaseError("broken index")


def test_the_log_keeps_the_owner_s_own_words(stored, served, writer):  # noqa: F811
    """Defect: the removal clears an entry of the activity log up to the next entry of the service, and takes a section
    that the owner wrote between the two. Or the log keeps the path, and the reply does not name the log."""
    log = kbdir.managed_join("log.md")
    ((raw,),) = store_rows(stored, "SELECT body FROM store_pages WHERE path = ?", log)
    own = b"\n## My own plan\n\nAsk the pilot about the quay.\n"
    save(writer, (log, bytes(raw).rstrip(b"\n") + b"\n" + own))
    settle(stored, writer)
    remove(stored)

    assert work(stored, writer).state == removal.REMOVED

    kept = (stored / log).read_bytes()
    assert kept.endswith(own)
    assert b"harbour-notes" in kept  # the date, the kind of change and the path
    assert places.STEPS["mentions"].label in removal_work.names_kept()
    assert holding(stored) == {}


def test_exports_receipts_and_late_copies_go(stored, served, writer):  # noqa: F811
    """Defect: a file that names no row of the store keeps the text: the export of a held edit, the reason of a
    correction, or a copy that another process finished after the first look."""
    settle(stored, writer)
    folder = state_paths.vault_state_dir(stored)
    for _ in range(2):
        held._export(stored, SOURCE, b"zqwumbat, as the owner changed it")
    neighbour, _ = held._export(stored, SOURCE.replace("notes.md", "notes.second.md"), b"another page")
    ((identity,),) = store_rows(stored, "SELECT exomem_id FROM identities WHERE path = ?", SOURCE)
    receipt = source_corrections._receipt_path(stored, memory_refs.memory_ref(identity))
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text('{"reason": "the zqwumbat was the zqwdahlia"}')
    remove(stored)
    worker = removal_work.Worker(stored, run=lambda unit: unit(writer))
    assert worker.run_pass(retry_now=True)

    (folder / ".lexical.sqlite.rebuild-0.tmp").write_bytes(b"zqwumbat")
    with closing(sqlite3.connect(context_catalogue.sidecar_path(stored))) as conn, conn:
        conn.execute(f"INSERT INTO entries SELECT {', '.join(_late(conn))} FROM entries LIMIT 1")  # noqa: S608

    assert work(stored, writer).state == removal.REMOVED
    assert holding(stored) == {}
    assert neighbour.read_bytes() == b"another page"
    assert not receipt.exists()


def _columns(conn, table):
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _late(conn):
    """A row as a writer that read the Source before its removal would write it."""
    late = {"entry_id": "late", "path": SOURCE, "title": "zqwumbat"}
    return [f"'{late[column]}'" if column in late else column for column in _columns(conn, "entries")]


def test_a_repeated_request_never_saves_the_source_again(stored, served, writer):  # noqa: F811
    """Defect: the kept answer of the save holds the Source's path and title, or its deletion lets the same request
    save the Source a second time."""
    settle(stored, writer)
    receipts = writer_lease.get_manager().idempotency
    assert receipts.run("save-1", "digest", lambda: {"path": SOURCE, "title": "zqwumbat"})["path"] == SOURCE
    other = {"path": CITING, "title": "Harbour review"}
    assert receipts.run("save-2", "digest", lambda: dict(other)) == other
    remove(stored)

    assert work(stored, writer).state == removal.REMOVED

    assert b"zqwumbat" not in receipts.path.read_bytes()
    saves = []
    with pytest.raises(Exception) as unknown:  # noqa: PT011 - the service's own type for this answer is private
        receipts.run("save-1", "digest", lambda: saves.append(1))
    assert saves == []
    assert "outcome" in str(unknown.value).lower()
    assert receipts.run("save-2", "digest", lambda: saves.append(1)) == {**other, "replayed": True}
    assert saves == []


WRITERS = {
    "embeddings": lambda root: catch_up(root),
    "working set": lambda root: working_set_index.WorkingSetIndex(root).rebuild(),
    "catalogue": lambda root: context_catalogue.ContextCatalogue(root).rebuild(),
}


@pytest.mark.parametrize("index", WRITERS)
def test_an_index_writer_that_read_the_source_before_its_removal_writes_nothing(
    stored, served, writer, monkeypatch, index,  # noqa: F811
):
    """Defect: a writer reads the pages, the removal clears the index, and the writer puts the text back."""
    save(writer, ("Knowledge Base/Notes/Quay.md", b"---\ntitle: Quay\ntype: note\n---\n# Quay\n\nThe quay is dry.\n"))
    derivation.drain(stored.resolve(), writer)
    if index != "embeddings":
        catch_up(stored)
    ask, removed = sidecar_store.require_unchanged, []

    def after_a_removal():
        if not removed:
            removed.append(remove(stored))
            derivation.drain(stored.resolve(), writer)
        ask()

    monkeypatch.setattr(sidecar_store, "require_unchanged", after_a_removal)
    WRITERS[index](stored)

    assert removed
    path = {"embeddings": embeddings.get_embedding_index(stored).path,
            "working set": working_set_index.sidecar_path(stored), "catalogue": context_catalogue.sidecar_path(stored)}[index]
    with closing(sqlite3.connect(path)) as conn:
        held_paths = {value for table, column in (("chunks", "file_path"), ("anchors", "path"), ("entries", "path"))
                      for (value,) in _values(conn, table, column)}
    assert held_paths
    assert SOURCE not in held_paths


def _values(conn, table, column):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone() or (
            column not in _columns(conn, table)):
        return []
    return conn.execute(f"SELECT DISTINCT {column} FROM {table}").fetchall()  # noqa: S608
