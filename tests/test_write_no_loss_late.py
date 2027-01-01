"""A refusal that reaches a save after its caller left is kept, once, with the content that save carried.

The collection store's queue lets a caller leave on `MUTATION_ACKNOWLEDGEMENT_PENDING` while the accepted request still
runs. When that request later ends refused before any commit, nothing else holds the input.
"""

from __future__ import annotations

import sqlite3
import threading

import pytest
import test_collection_store_service
from test_collection_store_service import CID, LATER, call
from test_write_no_loss import _kept_rows

from evermatter import request_budget, write_intake
from evermatter.cli_ops import OpError
from evermatter.collection_store.writer import CollectionWriter

# The store service fixture is the one real store in the suite; it needs its module's helpers.
service = test_collection_store_service.service

_APPEND = dict(action="append", collection=CID, item={"title": "Late refused"}, item_key=LATER, why="late refusal")


def _attempt_counts(root) -> list[int]:
    with sqlite3.connect(write_intake.store_path(root)) as conn:
        return [row[0] for row in conn.execute("SELECT attempt_count FROM intake WHERE state = 'kept' ORDER BY seq")]


def _leave_then_end(service, monkeypatch, outcome: str, **arguments) -> None:
    """Send `arguments` as a save whose leaf ends `outcome` only after its caller left with a pending refusal."""
    release, finished = threading.Event(), threading.Event()
    append = CollectionWriter.append_record

    def late(writer, *args, **kwargs):
        assert release.wait(10), "the test did not release the accepted save"
        try:
            if outcome == "refused":
                raise OpError("INVALID_ARGUMENT", "the late refusal comes before any commit")
            return append(writer, *args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(CollectionWriter, "append_record", late)
    token = request_budget.set_current(request_budget.RequestBudget(
        seconds=request_budget.DELIVERY_RESERVE_SECONDS + 2.0))
    try:
        with pytest.raises(OpError) as pending:
            call(service.root, "record_memory", **arguments)
    finally:
        request_budget.reset_current(token)
        release.set()
    assert pending.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING"
    assert finished.wait(10), "the accepted save did not end"


def _until_kept(root, count: int) -> None:
    pause = threading.Event()
    for _ in range(100):
        try:
            if len(_kept_rows(root)) >= count:
                return
        except sqlite3.OperationalError:  # the intake store does not exist until the first row is kept
            pass
        pause.wait(0.1)


def test_a_keyed_save_refused_after_its_caller_left_is_kept_at_the_claim_site(service, monkeypatch) -> None:
    """A late uncommitted refusal of an abandoned keyed request leaves one row holding the save's arguments."""
    _leave_then_end(service, monkeypatch, "refused", idempotency_key="late-refused-key", **_APPEND)
    _until_kept(service.root, 1)
    (row,) = _kept_rows(service.root)
    assert row["command"] == "record_memory"
    assert row["arguments"]["item"] == {"title": "Late refused"}
    assert row["attempts"] == 1
    # The row is written before the claim is deleted, so wait for the delete: no claim keeps an input afterwards.
    pause = threading.Event()
    for _ in range(100):
        with service.manager.idempotency._connect() as conn:  # noqa: SLF001
            held = conn.execute("SELECT COUNT(*) FROM mutations WHERE arguments IS NOT NULL").fetchone()[0]
        if held == 0:
            break
        pause.wait(0.1)
    assert held == 0


def test_an_unkeyed_save_refused_after_its_caller_left_is_kept_by_the_completion_hook(service, monkeypatch) -> None:
    """With no claim, the hook that follows the request's end writes the row, and a second write changes nothing."""
    from evermatter import writer_lease

    seen: list = []
    keep = writer_lease.keep_abandoned_request

    def twice(attempt, error):
        seen.append(attempt)
        keep(attempt, error)
        keep(attempt, error)

    monkeypatch.setattr(writer_lease, "keep_abandoned_request", twice)
    _leave_then_end(service, monkeypatch, "refused", **_APPEND)
    _until_kept(service.root, 1)
    (row,) = _kept_rows(service.root)
    assert row["arguments"]["item"] == {"title": "Late refused"}
    assert seen and _attempt_counts(service.root) == [1]


@pytest.mark.parametrize("keyed", [False, True])
def test_a_late_refusal_of_an_arrival_leaves_the_save_to_its_session(service, monkeypatch, keyed) -> None:
    """The session repeats the save itself, so no row and no changed session record competes with it."""
    from evermatter import write_intake_kept

    ended: list = []

    class Session:
        def end_retries(self, ref):
            ended.append(ref)

    key = {"idempotency_key": "late-arrival"} if keyed else {}
    append = CollectionWriter.append_record
    token = write_intake_kept.arrival_session.set(Session())
    try:
        _leave_then_end(service, monkeypatch, "refused", **key, **_APPEND)
        monkeypatch.setattr(CollectionWriter, "append_record", append)
        # The store runs one request at a time, so this repeat starts after the refused one has settled.
        call(service.root, "record_memory", **key, **_APPEND)
    finally:
        write_intake_kept.arrival_session.reset(token)
    assert ended == []
    with write_intake._write(service.root, create=True) as conn:  # noqa: SLF001
        assert conn.execute("SELECT COUNT(*) FROM intake WHERE state = 'kept'").fetchone()[0] == 0


def test_a_save_that_commits_after_its_caller_left_keeps_nothing(service, monkeypatch) -> None:
    _leave_then_end(service, monkeypatch, "committed", idempotency_key="late-commit-keeps-none", **_APPEND)
    assert _kept_rows(service.root) == []


def test_a_refusal_the_caller_waits_for_is_kept_once_by_the_seam(service, monkeypatch) -> None:
    """The claim site writes no row for a request that nobody abandoned: the seam's row is the only one."""

    def refuse(*_args, **_kwargs):
        raise OpError("INVALID_ARGUMENT", "refused at once")

    monkeypatch.setattr(CollectionWriter, "append_record", refuse)
    with pytest.raises(OpError):
        call(service.root, "record_memory", idempotency_key="refused-in-wait", **_APPEND)
    assert _attempt_counts(service.root) == [1]
