"""A save that was committed keeps its answer, its files and its request key, whatever a later step does.

Each kind of save (a page, a record, an original file, a batch of files) meets one error directly after
its COMMIT. The case then reads the answer, sends the same request again, and counts what is stored.
"""

from __future__ import annotations

import hashlib
import io
from contextlib import contextmanager

import pytest
from test_collection_store_writer import CID, create, store  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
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
from evermatter import vault as files
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, preview, views
from evermatter.vault_store import derivation, write

LINE = "The outer buoy is unlit."
SECTION = b"\n## Markers\n\nThe inner buoy is lit.\n"
COMMITTED = "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"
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
        except (OSError, OpError) as error:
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
