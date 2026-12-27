"""A save that was committed keeps its answer, its files and its request key, whatever a later step does.

Each kind of save (a page, a record, an original file, a batch of files) meets one error directly after
its COMMIT. The case then reads the answer, sends the same request again, and counts what is stored.
"""

from __future__ import annotations

import hashlib
import io
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import DBAPIError
from test_collection_store_history import _import_history
from test_collection_store_writer import CID, KEY, create, manifest_text, store  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_records_bulk_upsert import EVIDENCE, _evidence
from test_vault_store_migration import vault as vault  # noqa: F401
from test_vault_store_read_write import (  # noqa: F401
    ALPHA,
    DIAGRAM,
    put,
    rows,
    stored,
    stored_body,
    writer,
)

from evermatter import edit, request_budget, writer_lease
from evermatter import structured_collections as collections
from evermatter import vault as files
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, preview, views
from evermatter.collection_store.writer import CollectionWriter
from evermatter.vault_store import batch as store_batch
from evermatter.vault_store import derivation, rederive, write

LINE = "The outer buoy is unlit."
SECTION = b"\n## Markers\n\nThe inner buoy is lit.\n"
COMMITTED = "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"
UNKNOWN = "MUTATION_OUTCOME_UNKNOWN"
BINARY = "SELECT sha256, size FROM store_binaries WHERE path = ?"
AUDIT = "SELECT count(*) FROM store_audit WHERE path = ?"


class Caller:
    """One caller that sends the same request, with the same key, as often as a case asks."""

    def __init__(self, folder, save):
        self.path, self.save, self.runs = folder / "claims" / "idempotency.sqlite", save, 0

    def leaf(self):
        # The command wrapper judges an error this way before the claim sees it.
        self.runs += 1
        try:
            return self.save()
        except (Exception, request_budget.ReadBudgetExhausted) as error:
            if writer_lease._raised_after_commit(error, writer_lease.active_mutation_committed()):
                raise writer_lease._lost_result_error(None) from error
            if isinstance(error, request_budget.ReadBudgetExhausted):
                raise connection.stopped_save(error) from error
            raise

    def send(self):
        """The answer, or the code or name of the error that came instead."""
        active = writer_lease._ACTIVE_MUTATION_TRACE.set(("request", "observe_memory", "receipt"))
        observed = writer_lease._ACTIVE_MUTATION_COMMITTED.set(False)
        requested = writer_lease._ACTIVE_REQUESTED_COMMIT.set(False)
        try:
            return writer_lease.IdempotencyStore(self.path).run(
                "buoy", "same-save", self.leaf, commit_observed=writer_lease.active_mutation_committed,
            )
        except (OSError, sqlite3.Error, OpError) as error:
            return getattr(error, "code", type(error).__name__)
        finally:
            writer_lease._ACTIVE_REQUESTED_COMMIT.reset(requested)
            writer_lease._ACTIVE_MUTATION_COMMITTED.reset(observed)
            writer_lease._ACTIVE_MUTATION_TRACE.reset(active)


def stop_the_step_after_commit(monkeypatch, error, durable):
    """The first derivation step after a COMMIT raises ``error``, once ``durable`` found the save in the store."""
    usual = derivation.committed

    def stop_once(*args):
        monkeypatch.setattr(derivation, "committed", usual)
        durable()
        raise error

    monkeypatch.setattr(derivation, "committed", stop_once)


def stop_the_commit_log(monkeypatch, durable):
    """The first note of a committed batch raises, once ``durable`` found the batch in the store and on disk."""
    usual = writer_lease.log_active_mutation_phase

    def stop_once(phase, **fields):
        if phase != "canonical_files_committed":
            return usual(phase, **fields)
        monkeypatch.setattr(writer_lease, "log_active_mutation_phase", usual)
        durable()
        raise OSError("commit log unavailable")

    monkeypatch.setattr(writer_lease, "log_active_mutation_phase", stop_once)


def original(root, name, content):
    """The write of one new original beside the vault's diagram, its path and its stored row."""
    rel, digest = DIAGRAM.replace("diagram.bin", name), hashlib.sha256(content).hexdigest()
    payload = files.PreparedBinaryContent(io.BytesIO(content), len(content), digest)
    plan = files.PlannedWrite(root / rel, payload, create_only=True, expected_hash=files.MISSING_CONTENT_HASH)
    return plan, rel, (digest, len(content))


@pytest.mark.parametrize("error", [
    OSError("derivation unavailable"), request_budget.ReadBudgetExhausted("derivation"),
], ids=["error", "deadline"])
def test_a_committed_page_is_answered_as_saved_and_saved_once(stored, writer, tmp_path, monkeypatch, error):  # noqa: F811
    write.commit(writer, put(ALPHA, stored_body(stored, ALPHA) + SECTION))
    audited = rows(stored, AUDIT, ALPHA)[0][0]

    def append():
        edit.edit(stored, path=ALPHA, why="Add the survey result.", heading="Markers",
                  section_position="append", new_string=LINE)
        return "saved"

    def durable():
        assert stored_body(stored, ALPHA).count(LINE.encode()) == 1

    caller = Caller(tmp_path, append)
    with preview.preview_store(stored, writer.handle):
        stop_the_step_after_commit(monkeypatch, error, durable)
        answers = [caller.send(), caller.send()]
    durable()
    assert rows(stored, AUDIT, ALPHA)[0][0] - audited == 1
    assert (answers, caller.runs) == (["saved", "saved"], 1)
    assert derivation.owed(stored)


def test_a_committed_page_owes_its_rows_when_its_own_steps_stop(stored, writer, monkeypatch):  # noqa: F811
    derivation.settled(stored)
    stop_the_cache_after_commit(monkeypatch, writer)
    with pytest.raises(OSError, match="cache unavailable"):
        write.commit(writer, put(ALPHA, stored_body(stored, ALPHA) + SECTION))
    assert stored_body(stored, ALPHA).endswith(SECTION)
    assert derivation.owed(stored)


def test_a_committed_original_keeps_its_file_and_its_row(stored, writer, tmp_path, monkeypatch):  # noqa: F811
    content = b"The new diagram shows the outer buoy.\n"
    rel = original(stored, "survey.bin", content)[1]

    def keep():
        files.batch_atomic_write([original(stored, "survey.bin", content)[0]], vault_root=stored,
                                 post_commit_fanout=False)
        return "saved"

    def durable():
        assert rows(stored, BINARY, rel) == [(hashlib.sha256(content).hexdigest(), len(content))]
        assert (stored / rel).read_bytes() == content

    caller = Caller(tmp_path, keep)
    with preview.preview_store(stored, writer.handle):
        stop_the_step_after_commit(monkeypatch, OSError("derivation unavailable"), durable)
        answers = [caller.send(), caller.send()]
    durable()
    assert (answers, caller.runs) == (["saved", "saved"], 1)
    assert [path.name for path in (stored / rel).parent.glob("survey*")] == ["survey.bin"]


def survey(root):
    """Save one batch: a line on a page, and two new originals beside the diagram."""
    text = stored_body(root, ALPHA).decode() + LINE + "\n"
    originals = [original(root, name, name.encode()) for name in ("inner.bin", "outer.bin")]
    writes = [files.PlannedWrite(root / ALPHA, text), *(plan for plan, _rel, _row in originals)]

    def durable():
        assert stored_body(root, ALPHA).count(LINE.encode()) == 1
        for _plan, rel, row in originals:
            assert rows(root, BINARY, rel) == [row]
            assert (root / rel).read_bytes() == (root / rel).name.encode()

    return writes, durable


def test_a_committed_batch_keeps_every_file_and_is_saved_once(stored, writer, tmp_path, monkeypatch):  # noqa: F811
    durable = survey(stored)[1]

    def save():
        files.batch_atomic_write(survey(stored)[0], vault_root=stored, post_commit_fanout=False)
        return "saved"

    caller = Caller(tmp_path, save)
    with preview.preview_store(stored, writer.handle):
        stop_the_commit_log(monkeypatch, durable)
        answers = [caller.send(), caller.send()]
    durable()
    assert (answers, caller.runs) == ([COMMITTED, COMMITTED], 1)


def test_a_batch_that_its_deadline_stops_before_the_commit_leaves_no_file(stored, writer, monkeypatch):  # noqa: F811
    writes, durable = survey(stored)
    before, folder = stored_body(stored, ALPHA), (stored / DIAGRAM).parent
    listed = sorted(path.name for path in folder.iterdir())
    usual = store_batch._reason

    def stop_at_the_deadline():
        monkeypatch.setattr(store_batch, "_reason", usual)
        assert (folder / "outer.bin").exists()
        budget.deadline = 0.0
        request_budget.checkpoint()

    budget = request_budget.RequestBudget(seconds=60)
    monkeypatch.setattr(store_batch, "_reason", stop_at_the_deadline)
    with preview.preview_store(stored, writer.handle):
        with request_budget.checking_budget(budget), pytest.raises(request_budget.ReadBudgetExhausted):
            files.batch_atomic_write(writes, vault_root=stored, post_commit_fanout=False)
        assert stored_body(stored, ALPHA) == before
        assert sorted(path.name for path in folder.iterdir()) == listed
        files.batch_atomic_write(survey(stored)[0], vault_root=stored, post_commit_fanout=False)
    durable()


def test_a_committed_batch_answers_when_its_staging_folder_cannot_be_removed(stored, writer, monkeypatch, caplog):  # noqa: F811
    writes, durable = survey(stored)
    usual = files._cleanup_batch_workspaces
    monkeypatch.setattr(files, "_cleanup_batch_workspaces", lambda *args, **kwargs: usual(*args, **kwargs) or True)

    with preview.preview_store(stored, writer.handle):
        saved = files.batch_atomic_write(writes, vault_root=stored, post_commit_fanout=False)

    durable()
    assert saved == [write.path for write in writes]
    assert "staging folder" in caplog.text


def test_a_deadline_before_the_commit_still_returns_the_receipt_of_a_page(stored, writer, monkeypatch):  # noqa: F811
    before, steps = stored_body(stored, ALPHA), []

    def retire():
        request_budget.checkpoint()
        steps.append("returned")

    def stop_at_the_deadline():
        budget.deadline = 0.0
        request_budget.checkpoint()

    receipt = files._BatchFileWitness(lambda: steps.append("begun"), lambda: steps.append("sealed"), retire)
    page = files.PlannedWrite(stored / ALPHA, before.decode() + LINE + "\n")
    budget = request_budget.RequestBudget(seconds=60)
    monkeypatch.setattr(store_batch, "_reason", stop_at_the_deadline)
    with preview.preview_store(stored, writer.handle), request_budget.checking_budget(budget):
        with pytest.raises(request_budget.ReadBudgetExhausted):
            files.batch_atomic_write(
                [page], vault_root=stored, post_commit_fanout=False,
                _publish_originals=lambda: None, _file_commit_witness=receipt,
            )
    assert steps == ["begun", "returned"] and stored_body(stored, ALPHA) == before


@pytest.mark.parametrize("drain", [
    writer_lease._drain_post_terminal_fanout, writer_lease._drain_post_terminal_housekeeping,
], ids=["derived work", "housekeeping"])
def test_work_after_the_answer_never_replaces_it_at_a_deadline(drain):
    done = []

    def stop():
        raise request_budget.ReadBudgetExhausted("derivation")

    drain([stop, lambda: done.append("next")])
    assert done == ["next"]


def test_a_bookkeeping_batch_keeps_its_files_and_marks_no_save(stored, writer, monkeypatch):  # noqa: F811
    writes, durable = survey(stored)
    active = writer_lease._ACTIVE_MUTATION_TRACE.set(("request", "observe_memory", "receipt"))
    observed = writer_lease._ACTIVE_MUTATION_COMMITTED.set(False)
    try:
        with preview.preview_store(stored, writer.handle):
            stop_the_commit_log(monkeypatch, durable)
            with pytest.raises(OSError, match="commit log unavailable"):
                files.batch_atomic_write(writes, vault_root=stored, post_commit_fanout=False, commit_point=False)
        assert not writer_lease.active_mutation_committed()
    finally:
        writer_lease._ACTIVE_MUTATION_COMMITTED.reset(observed)
        writer_lease._ACTIVE_MUTATION_TRACE.reset(active)
    durable()


@pytest.mark.parametrize("error", [
    OpError("MUTATION_BUSY", "The view could not take the boundary.", None),
    request_budget.ReadBudgetExhausted("views"),
], ids=["error", "deadline"])
def test_a_committed_record_is_answered_as_saved_and_saved_once(store, tmp_path, monkeypatch, error):  # noqa: F811
    create(store)
    stage_all, boundary = views.PublicationBatch.stage_all, views.PublicationBatch._boundary
    count = "SELECT count(*) FROM items"

    def stage_with_cleanup(batch):
        monkeypatch.setattr(views.PublicationBatch, "stage_all", stage_all)
        stage_all(batch)
        # A recovered view can leave a stage to clean after the record commits.
        batch.cleanup.append((None, None, "unfinished-stage", ""))

    @contextmanager
    def refuse_after_commit(batch):
        if batch.committed:
            monkeypatch.setattr(views.PublicationBatch, "_boundary", boundary)
            assert store.connection.execute(count).fetchone() == (1,)
            raise error
        with boundary(batch):
            yield

    monkeypatch.setattr(views.PublicationBatch, "stage_all", stage_with_cleanup)
    monkeypatch.setattr(views.PublicationBatch, "_boundary", refuse_after_commit)
    caller = Caller(tmp_path, lambda: store.append_record(
        CID, item={"title": "Outer buoy"}, why="Record the survey result."))
    first, again = caller.send(), caller.send()
    assert views.PublicationBatch._boundary is boundary
    assert store.connection.execute(count).fetchone() == (1,)
    assert isinstance(first, dict), first
    assert (first["outcome"], caller.runs) == ("committed", 1)
    assert "projection_pending" in first["warnings"]
    assert again["audit_correlation"] == first["audit_correlation"]


def stop_the_cache_after_commit(monkeypatch, store):  # noqa: F811
    """The release cache of the next transaction stops after the COMMIT, and once more when it is emptied for that."""
    cache = store.handle.release_cache
    finish = cache.finish

    def stop(committed):
        if not committed:
            monkeypatch.setattr(cache, "finish", finish)
            finish(False)
        raise OSError("cache unavailable")

    monkeypatch.setattr(cache, "finish", stop)


ROW = {"title": "Outer buoy"}
TRANSITIONS = "SELECT count(*) FROM txns"


def append(store):  # noqa: F811
    return lambda: store.append_record(CID, item=ROW, why="Record the survey result.")


def append_many(store):  # noqa: F811
    _evidence(store.root)
    guard = store.inspect_collection(CID)["lifecycle_guards"]["expected_container_hash"]
    return lambda: store.bulk_upsert_records(
        CID, rows=[{"item": ROW}], source=EVIDENCE, why="Record the survey results.", expected_container_hash=guard)


def update(store):  # noqa: F811
    saved = store.append_record(CID, item=ROW, item_key=KEY, why="Record the survey result.")
    return lambda: store.update_record(
        CID, item_key=KEY, changes={"title": "Inner buoy"}, why="Correct the name.",
        expected_container_hash=saved["after_container_hash"], expected_item_version=saved["after_item_hash"])


def revise(store):  # noqa: F811
    guards = store.inspect_collection(CID)["lifecycle_guards"]
    return lambda: store.revise_collection(
        CID, manifest_text=manifest_text().replace("title: Work", "title: Survey"), why="Name the survey.", **guards)


@pytest.mark.parametrize("change", [append, append_many, update, revise])
def test_a_committed_record_change_is_marked_at_its_commit(store, tmp_path, monkeypatch, change):  # noqa: F811
    create(store)
    save = change(store)
    before = store.connection.execute(TRANSITIONS).fetchone()[0]
    caller = Caller(tmp_path, save)
    stop_the_cache_after_commit(monkeypatch, store)
    first = caller.send()
    caller.send()
    assert (first, caller.runs) == (COMMITTED, 1)
    assert store.connection.execute(TRANSITIONS).fetchone()[0] - before == 1


@pytest.mark.parametrize("step", ["close", "follow"])
def test_a_committed_record_keeps_its_answer_when_its_last_view_step_stops(
    store, tmp_path, monkeypatch, step,  # noqa: F811
):
    create(store)
    close = views.PublicationBatch.close

    def close_once(batch):
        monkeypatch.setattr(views.PublicationBatch, "close", close)
        close(batch)
        if step == "close":
            raise OSError("view directory unavailable")
        batch.plans_moved = True

    def refuse(_writer):
        raise OSError("plans unavailable")

    monkeypatch.setattr(views.PublicationBatch, "close", close_once)
    monkeypatch.setattr(CollectionWriter, "_follow_plans", refuse)
    caller = Caller(tmp_path, append(store))
    first, again = caller.send(), caller.send()
    assert isinstance(first, dict), first
    assert (first["outcome"], caller.runs) == ("committed", 1)
    assert "projection_pending" in first["warnings"]
    assert again["audit_correlation"] == first["audit_correlation"]


def test_a_committed_rebaseline_is_marked_at_its_commit(store, tmp_path, monkeypatch):  # noqa: F811
    gaps = _import_history(tmp_path, store)["gaps"]
    guards = store.inspect_collection(CID)["lifecycle_guards"]

    def stop_after_the_receipt():
        store.rebaseline_collection(CID, **guards, acknowledged_gap_codes=gaps, why="Accept the imported history.")
        raise OSError("the answer could not be written")

    caller = Caller(tmp_path, stop_after_the_receipt)
    assert (caller.send(), caller.runs) == (COMMITTED, 1)
    assert store.inspect_collection(CID)["audit"]["status"] == "acknowledged_gap"


def test_a_held_record_marks_no_save(store):  # noqa: F811
    create(store)
    active = writer_lease._ACTIVE_MUTATION_TRACE.set(("request", "record_memory", "receipt"))
    observed = writer_lease._ACTIVE_MUTATION_COMMITTED.set(False)
    try:
        with pytest.raises(collections.CollectionError) as refusal:
            store.append_record(CID, item={**ROW, "count": "seven"}, why="Record the survey result.")
        assert not writer_lease.active_mutation_committed()
    finally:
        writer_lease._ACTIVE_MUTATION_COMMITTED.reset(observed)
        writer_lease._ACTIVE_MUTATION_TRACE.reset(active)
    assert refusal.value.details["held"]["held_id"]
    assert store.connection.execute("SELECT count(*) FROM held_candidates").fetchone() == (1,)


def test_a_committed_transaction_ends_without_the_error_of_its_cache(stored, writer, monkeypatch):  # noqa: F811
    cache, seen = writer.handle.release_cache, []
    finish = cache.finish

    def stop_once(committed):
        monkeypatch.setattr(cache, "finish", finish)
        seen.append(committed)
        raise ValueError("cache unavailable")

    monkeypatch.setattr(cache, "finish", stop_once)
    with writer.handle.transaction() as tx:
        tx.execute("INSERT INTO store_meta(key, value) VALUES ('survey', '1')")
    assert seen == [True]
    assert rows(stored, "SELECT value FROM store_meta WHERE key = 'survey'") == [("1",)]
    assert not cache.states and not cache.projections
    with writer.handle.transaction() as tx:
        assert tx.execute("DELETE FROM store_meta WHERE key = 'survey'").rowcount == 1


def test_a_transaction_that_the_store_ended_is_not_committed(stored, writer):  # noqa: F811
    seen = []
    with pytest.raises(writer_lease.CommitUnconfirmed):
        with writer.handle.transaction(committed=lambda: seen.append("committed")) as tx:
            tx.execute("INSERT INTO store_meta(key, value) VALUES ('survey', '1')")
            # SQLite does this by itself after some errors, such as a failed read.
            tx.execute("ROLLBACK")
    assert not seen
    assert rows(stored, "SELECT value FROM store_meta WHERE key = 'survey'") == []


@pytest.mark.parametrize("compare", ["proof", "labels"])
@pytest.mark.parametrize("ended", [True, False])
def test_a_comparison_never_hides_the_end_of_its_transaction(tmp_path, monkeypatch, compare, ended):
    def stop(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    rel = "Knowledge Base/_Schema/labels.md"
    tx = SimpleNamespace(execute=stop, in_transaction=not ended)
    monkeypatch.setattr(rederive, "is_overlay_source", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(rederive, "configured_overlays", lambda *_args: frozenset())
    from evermatter.vocabulary import instances

    monkeypatch.setattr(instances, "match_overlay", lambda *_args: SimpleNamespace(promotion="auto-register"))
    proof = SimpleNamespace(path=rel, apply=stop) if compare == "proof" else None

    def changes():
        return rederive.changes_rows(tx, tmp_path, (rel,), {rel: b"labels"}, proof=proof)

    if ended:
        with pytest.raises(sqlite3.OperationalError):
            changes()
    else:
        assert changes() is True


def refuse_the_commit_over_it(action, name, value, *_rest):
    written = action == sqlite3.SQLITE_PRAGMA and name == "user_version" and value
    return sqlite3.SQLITE_DENY if written else sqlite3.SQLITE_OK


def stop_the_sync_of_the_commit(monkeypatch, handle, *, for_good=False):
    """The next COMMIT writes its rows to the log and then fails in its sync, so the store's index misses them.

    ``for_good`` refuses the commit that would write over them as well.
    """
    usual, index = handle.core.commit, Path(f"{handle.path}-shm")

    def stop_once():
        monkeypatch.setattr(handle.core, "commit", usual)
        # The index begins with two copies of its header, which names the last committed entry of the log.
        header = index.read_bytes()[:96]
        usual()
        with index.open("r+b") as file:
            file.write(header)
        if for_good:
            handle.connection.set_authorizer(refuse_the_commit_over_it)
        raise DBAPIError("COMMIT", None, sqlite3.OperationalError("disk I/O error"))

    monkeypatch.setattr(handle.core, "commit", stop_once)


def fill_the_disk_at_the_commit(monkeypatch, handle):
    """The next COMMIT finds no room for its rows, which ends the transaction. The commit after it finds none either."""
    usual = handle.core.commit

    def stop_once():
        monkeypatch.setattr(handle.core, "commit", usual)
        handle.connection.execute("ROLLBACK")
        handle.connection.set_authorizer(refuse_the_commit_over_it)
        full = sqlite3.OperationalError("database or disk is full")
        full.sqlite_errorcode = sqlite3.SQLITE_FULL
        raise DBAPIError("COMMIT", None, full)

    monkeypatch.setattr(handle.core, "commit", stop_once)


def as_the_next_start_reads_it(handle, folder, query, *values):
    """The rows in a copy of the store's file and log, without the index that a stopped process leaves behind."""
    folder.mkdir()
    for suffix in ("", "-wal"):
        (folder / f"store{suffix}").write_bytes(Path(f"{handle.path}{suffix}").read_bytes())
    conn = sqlite3.connect(folder / "store")
    try:
        return conn.execute(query, values).fetchall()
    finally:
        conn.close()


@pytest.mark.parametrize("for_good", [False, True], ids=["once", "for good"])
def test_a_commit_that_failed_in_its_sync_is_taken_back_or_unknown(
    stored, writer, tmp_path, monkeypatch, caplog, for_good,  # noqa: F811
):
    content = b"The new diagram shows the outer buoy.\n"
    _plan, rel, row = original(stored, "survey.bin", content)

    def keep():
        files.batch_atomic_write([original(stored, "survey.bin", content)[0]], vault_root=stored,
                                 post_commit_fanout=False)
        return "saved"

    caller = Caller(tmp_path, keep)
    with preview.preview_store(stored, writer.handle):
        stop_the_sync_of_the_commit(monkeypatch, writer.handle, for_good=for_good)
        first = caller.send()
        later = as_the_next_start_reads_it(writer.handle, tmp_path / "later", BINARY, rel)
        kept = (stored / rel).exists()
        writer.handle.connection.set_authorizer(None)
        again = caller.send()
    if for_good:
        # The next start can find the row, so its file and its claim are there too.
        assert (first, later, kept) == (UNKNOWN, [row], True)
        assert (again, caller.runs) == (UNKNOWN, 1)
        (said,) = [entry for entry in caplog.records if (entry.name, entry.levelname) == (connection.__name__, "ERROR")]
        assert "disk I/O error" in str(said.exc_info[1])
    else:
        assert (first, later, kept) == ("OperationalError", [], False)
        assert (again, caller.runs) == ("saved", 2)
        assert rows(stored, BINARY, rel) == [row]


def test_a_save_that_a_full_disk_stopped_is_made_once_there_is_room(
    stored, writer, tmp_path, monkeypatch,  # noqa: F811
):
    content = b"The new chart shows the inner buoy.\n"
    _plan, rel, row = original(stored, "chart.bin", content)

    def keep():
        files.batch_atomic_write([original(stored, "chart.bin", content)[0]], vault_root=stored,
                                 post_commit_fanout=False)
        return "saved"

    caller = Caller(tmp_path, keep)
    with preview.preview_store(stored, writer.handle):
        fill_the_disk_at_the_commit(monkeypatch, writer.handle)
        first = caller.send()
        assert (first, (stored / rel).exists(), rows(stored, BINARY, rel)) == ("OperationalError", False, [])
        writer.handle.connection.set_authorizer(None)
        assert (caller.send(), caller.runs) == ("saved", 2)
    assert (stored / rel).read_bytes() == content and rows(stored, BINARY, rel) == [row]


def test_a_record_with_an_unknown_commit_is_not_saved_again(store, tmp_path, monkeypatch):  # noqa: F811
    create(store)
    caller = Caller(tmp_path, append(store))
    stop_the_sync_of_the_commit(monkeypatch, store.handle, for_good=True)
    first = caller.send()
    store.handle.connection.set_authorizer(None)
    assert (first, caller.send(), caller.runs) == (UNKNOWN, UNKNOWN, 1)
