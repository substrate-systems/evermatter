"""A save whose store request outlives the ceiling answers "Not confirmed yet" with an open receipt.

The receipt is written before the store request is marked abandoned. A late commit settles it as applied; a late
uncommitted refusal is left to the drainer's replay under the original identity; while the request still runs here,
the receipt holds the head of the drainer's queue.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
import test_collection_store_service
from test_collection_store_service import CID, LATER, OWNER, call, titles

from evermatter import auth_sessions, commands, request_budget, write_intake, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import ClientBinding, OriginSessionBinding, request_scope
from evermatter.vault import BatchTargetSummary, BatchWriteError

service = test_collection_store_service.service

_APPEND = dict(action="append", collection=CID, item={"title": "Receipted row"}, item_key=LATER, why="receipt")
# A row append is named by its item's title, as the notice names it.
_SUMMARY = "Not confirmed yet: Evermatter is still finishing Receipted row and will tell you the outcome on your next call."


@pytest.fixture(autouse=True)
def _ceiling(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    request.getfixturevalue("service")  # the store's own setup saves run before the ceiling applies
    monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", "300")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", "1000")


def _rows(root: Path) -> list[dict]:
    with sqlite3.connect(write_intake.store_path(root)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT state, attempts, commit_reached, replay_key IS NOT NULL AS replay_key, "
            "arguments IS NOT NULL AS has_arguments, error, kept_custody FROM intake ORDER BY seq"
        ).fetchall()
    return [dict(row) for row in rows]


def _wait_for(check, seconds: float = 15.0) -> None:
    deadline = time.monotonic() + seconds
    while not check() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert check()


def _hold_the_append(monkeypatch: pytest.MonkeyPatch, *, then=None) -> threading.Event:
    """Make the next `append_record` wait for the returned event, then run `then` or the real append."""
    release = threading.Event()
    append = CollectionWriter.append_record

    def held(writer, *args, **kwargs):
        assert release.wait(30)
        return then(writer, *args, **kwargs) if then is not None else append(writer, *args, **kwargs)

    monkeypatch.setattr(CollectionWriter, "append_record", held)
    return release


def _slow_save(root: Path, key: str):
    token = request_budget.set_current(request_budget.RequestBudget(seconds=request_budget.DELIVERY_RESERVE_SECONDS + 4.0))
    try:
        return call(root, "record_memory", idempotency_key=key, **_APPEND)
    finally:
        request_budget.reset_current(token)


def test_a_request_past_the_ceiling_answers_not_confirmed_yet_and_its_late_commit_settles_the_receipt(
    service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a caller that left on acknowledgement pending held no reference, so its save was neither shown nor settled."""
    root = service.root
    write_intake.start(root)
    release = _hold_the_append(monkeypatch)
    try:
        started = time.monotonic()
        reply = _slow_save(root, "receipted")
        elapsed = time.monotonic() - started

        assert 0.9 <= elapsed < 2.5
        assert reply["user_summary"] == _SUMMARY
        assert reply["queued_write"]["ref"].startswith(write_intake.REF_PREFIX)
        # The receipt holds the head while its request runs here: the drainer does not replay it.
        time.sleep(1.0)
        assert _rows(root) == [{"state": "queued", "attempts": 0, "commit_reached": 0, "replay_key": 1,
                                "has_arguments": 1, "error": None, "kept_custody": 0}]
        release.set()
        _wait_for(lambda: [row["state"] for row in _rows(root)] == ["applied"])
    finally:
        release.set()
        write_intake.stop(root)

    (row,) = _rows(root)
    assert row["attempts"] == 0 and row["has_arguments"] == 0 and row["kept_custody"] == 0
    assert titles(root, CID) == ["Canonical", "Receipted row"]


def test_a_request_past_the_ceiling_is_receipted_while_the_issuer_cannot_confirm_its_login(
    service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the open receipt asked the issuer again inside the spent request budget, found the login unreadable,
    wrote no receipt, and the caller left on a bare `MUTATION_ACKNOWLEDGEMENT_PENDING` with no reference."""
    root = service.root
    write_intake.start(root)
    sender = replace(OWNER, client_binding=ClientBinding("https://issuer.invalid", "client-one"),
                     origin_session=OriginSessionBinding("login-a", "1", "mcp"))
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.UNREADABLE)
    release = _hold_the_append(monkeypatch)
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "record_memory")
    try:
        token = request_budget.set_current(
            request_budget.RequestBudget(seconds=request_budget.DELIVERY_RESERVE_SECONDS + 4.0))
        try:
            with write_intake.receipt_delivery() as delivery, request_scope(sender):
                reply = writer_lease.invoke_command(command, root, idempotency_key="unreadable-issuer", **_APPEND)
        finally:
            request_budget.reset_current(token)
        assert reply["queued_write"]["ref"].startswith(write_intake.REF_PREFIX)
        assert reply["user_summary"] == _SUMMARY
        assert [row["state"] for row in _rows(root)] == ["queued"]
        # The release check cannot confirm the login either, so the reply carries the save's own receipt.
        assert delivery.check_release(sender, has_unsettled=False) is False
        release.set()
        _wait_for(lambda: [row["state"] for row in _rows(root)] == ["applied"])
    finally:
        release.set()
        write_intake.stop(root)

    assert titles(root, CID) == ["Canonical", "Receipted row"]


@pytest.mark.parametrize("earlier", ["no-send", "an-unknown-send"])
def test_a_late_uncommitted_refusal_leaves_the_receipt_to_the_drainers_replay(
    service, monkeypatch: pytest.MonkeyPatch, earlier: str,
) -> None:
    """The request's own refusal settles nothing and keeps nothing: the replay under the same identity ends the row.

    Realistic failure: the request had replaced the unknown claim of an earlier send. If that claim stands again, the
    replay only reads it, and the save ends as not confirmed instead of with its refusal."""
    root = service.root
    write_intake.start(root)
    if earlier == "an-unknown-send":
        assert "queued_write" not in _slow_save(root, "refused-late")
        with writer_lease.get_manager().idempotency._connect() as claims:
            assert claims.execute("UPDATE mutations SET result = ? WHERE state = 'completed'",
                                  (writer_lease._OUTCOME_UNKNOWN_PAYLOAD,)).rowcount
    refused = OpError("ITEM_NOT_ALLOWED", "the row is refused for this test", details={"committed": False})

    def refuse(*_args, **_kwargs):
        raise refused

    release = _hold_the_append(monkeypatch, then=refuse)
    try:
        reply = _slow_save(root, "refused-late")
        assert reply["queued_write"]["ref"].startswith(write_intake.REF_PREFIX)
        release.set()
        _wait_for(lambda: [row["state"] for row in _rows(root)] == ["failed"])
    finally:
        release.set()
        write_intake.stop(root)

    (row,) = _rows(root)
    assert row["has_arguments"] == 1 and row["kept_custody"] == 0 and '"committed":false' in row["error"].replace(" ", "")
    assert titles(root, CID) == ["Canonical", *(["Receipted row"] if earlier == "an-unknown-send" else [])]


def test_a_late_coded_refusal_ends_the_receipt_failed_with_its_own_code(
    service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a late refusal raised as a coded `ValueError`, not an `OpError`, marked the receipt commit unconfirmed.
    The replay could then only read a claim that the refusal had deleted, so the save ended `MUTATION_OUTCOME_UNKNOWN`
    and its real reason was lost."""
    root = service.root
    write_intake.start(root)

    def refuse(*_args, **_kwargs):
        raise ValueError("SCHEMA_REQUIRED_FIELD: the row needs a reviewer")

    release = _hold_the_append(monkeypatch, then=refuse)
    try:
        reply = _slow_save(root, "coded-refusal-late")
        assert reply["queued_write"]["ref"].startswith(write_intake.REF_PREFIX)
        release.set()
        _wait_for(lambda: [row["state"] for row in _rows(root)] == ["failed"])
    finally:
        release.set()
        write_intake.stop(root)

    (row,) = _rows(root)
    error = json.loads(row["error"])
    assert error["code"] == "SCHEMA_REQUIRED_FIELD" and error.get("committed") is False
    assert row["commit_reached"] == 0 and row["has_arguments"] == 1
    assert titles(root, CID) == ["Canonical"]


def test_a_request_that_ends_while_the_receipt_is_written_is_settled_by_the_caller(
    service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The caller learns the outcome after writing the receipt, so it answers with it and settles the row once."""
    root = service.root
    write_intake.start(root)
    release = _hold_the_append(monkeypatch)
    accept = write_intake.Admission._accept  # noqa: SLF001

    def accept_slowly(self, **kwargs):
        receipt = accept(self, **kwargs)
        release.set()
        time.sleep(0.5)  # the request commits before the caller checks whether it is done
        return receipt

    monkeypatch.setattr(write_intake.Admission, "_accept", accept_slowly)
    try:
        reply = _slow_save(root, "ends-during-receipt")
        _wait_for(lambda: [row["state"] for row in _rows(root)] == ["applied"])
    finally:
        release.set()
        write_intake.stop(root)

    assert "queued_write" not in reply and reply["outcome"] == "committed"
    (row,) = _rows(root)
    assert row["attempts"] == 0 and row["kept_custody"] == 0
    assert titles(root, CID) == ["Canonical", "Receipted row"]


def _end_during_the_receipt(monkeypatch: pytest.MonkeyPatch, outcome: OpError) -> None:
    """Make the request end with `outcome` while its caller writes the open receipt."""
    release = _hold_the_append(monkeypatch, then=lambda *_args, **_kwargs: (_ for _ in ()).throw(outcome))
    accept = write_intake.Admission._accept  # noqa: SLF001

    def accept_slowly(self, **kwargs):
        receipt = accept(self, **kwargs)
        release.set()
        time.sleep(0.5)  # the request ends before the caller checks whether it is done
        return receipt

    monkeypatch.setattr(write_intake.Admission, "_accept", accept_slowly)


def test_a_request_refused_while_the_receipt_is_written_answers_with_the_refusal_and_keeps_the_input(
    service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The caller learns of a certain refusal before it leaves: its answer is that refusal and the kept input, not a receipt."""
    root = service.root
    write_intake.start(root)
    _end_during_the_receipt(monkeypatch, OpError("ITEM_NOT_ALLOWED", "refused for this test", details={"committed": False}))
    try:
        with pytest.raises(OpError) as refused:
            _slow_save(root, "refused-during-receipt")
    finally:
        write_intake.stop(root)

    assert refused.value.code == "ITEM_NOT_ALLOWED"
    (row,) = _rows(root)
    assert row["state"] == "kept" and row["kept_custody"] == 1 and row["has_arguments"] == 1
    assert titles(root, CID) == ["Canonical"]


def test_a_request_that_ends_uncertain_while_the_receipt_is_written_leaves_the_receipt_unconfirmed(
    service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect if the receipt were deleted: an uncertain end would leave the caller a reference to nothing."""
    root = service.root
    write_intake.start(root)
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 60.0)  # the drainer waits, so the row is read as left
    _end_during_the_receipt(monkeypatch, OpError(
        "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN", "the commit could not be acknowledged",
        details={"committed": None},
    ))
    try:
        reply = _slow_save(root, "uncertain-during-receipt")
    finally:
        write_intake.stop(root)

    assert reply["queued_write"]["ref"].startswith(write_intake.REF_PREFIX) and reply["user_summary"] == _SUMMARY
    assert _rows(root) == [{"state": "queued", "attempts": 0, "commit_reached": 1, "replay_key": 1,
                            "has_arguments": 1, "error": None, "kept_custody": 0}]


# --- OpenSpec settle-unknown-save-outcomes: an open receipt's unknown end is settled by its claim, or runs once.

_LOST = OpError("MUTATION_OUTCOME_UNKNOWN", "the store lost its answer", details={"status": "unknown", "committed": None})


def test_an_open_receipt_whose_request_ended_unknown_commits_once_on_the_same_call(
    service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the receipt's replay used the call's own key, so its unknown end refused that call for the whole retry
    window (task 1.2)."""
    root = service.root

    def initial_views_published() -> bool:
        # The fixture's first append can still occupy the store with view publication.
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            return reader.execute("SELECT 1 FROM projection_state WHERE state = 'pending' LIMIT 1").fetchone() is None

    _wait_for(initial_views_published)
    append = CollectionWriter.append_record
    write_intake.start(root)
    release = _hold_the_append(monkeypatch, then=lambda *_args, **_kwargs: (_ for _ in ()).throw(_LOST))
    try:
        assert _slow_save(root, "receipt-then-unknown")["user_summary"] == _SUMMARY
        release.set()
        _wait_for(lambda: [row["state"] for row in _rows(root)] == ["failed"])
        monkeypatch.setattr(CollectionWriter, "append_record", append)

        again = _slow_save(root, "receipt-then-unknown")
        _wait_for(lambda: titles(root, CID) == ["Canonical", "Receipted row"])
    finally:
        release.set()
        write_intake.stop(root)

    assert "identical retry" not in json.dumps(again)
    assert titles(root, CID) == ["Canonical", "Receipted row"]


@pytest.mark.parametrize("ending", [
    BatchWriteError("BATCH_ROLLBACK_INCOMPLETE", BatchTargetSummary(1, ("Notes/left-behind.md",), 0), False),
    RuntimeError("the store stopped"),
], ids=["incomplete rollback", "no public code"])
def test_an_open_receipt_whose_request_may_have_left_something_ends_unknown_and_runs_once(
    service, monkeypatch: pytest.MonkeyPatch, ending: Exception,
) -> None:
    """Defect: the drainer replayed a save whose batch could not be taken back, over the files that remained."""
    root, calls = service.root, []

    def broken(*_args, **_kwargs):
        calls.append(1)
        writer_lease.validate_active_write_fence()
        raise ending

    write_intake.start(root)
    release = _hold_the_append(monkeypatch, then=broken)
    try:
        assert _slow_save(root, "receipt-then-broken")["user_summary"] == _SUMMARY
        release.set()
        _wait_for(lambda: [row["state"] for row in _rows(root)] == ["failed"])
    finally:
        release.set()
        write_intake.stop(root)

    (row,) = _rows(root)
    assert json.loads(row["error"])["code"] == "MUTATION_OUTCOME_UNKNOWN" and row["has_arguments"] == 1
    assert calls == [1]


@pytest.mark.parametrize("first", ["the-sweep", "a-resend"])
def test_an_open_receipts_claim_that_commits_after_its_row_ended_unknown_ends_the_row_applied(
    service, monkeypatch: pytest.MonkeyPatch, first: str,
) -> None:
    """Defect: the row stayed "not confirmed" although its claim had committed, and its resend wrote the row twice
    (task 4.2). The row is ended unknown while the claim still runs here; a second process would hold it the same."""
    from evermatter import write_intake_unknown

    root = service.root
    write_intake.start(root)
    release = _hold_the_append(monkeypatch)
    try:
        assert _slow_save(root, "receipt-claim-commits-late")["user_summary"] == _SUMMARY
        with sqlite3.connect(write_intake.store_path(root)) as conn:
            conn.execute("UPDATE intake SET state = 'failed', error_code = 'MUTATION_OUTCOME_UNKNOWN', "
                         "outcome = '{\"outcome_unknown\": true}', finished_at = ?", (time.time(),))
            write_intake_unknown.install_claim_index(conn)
        release.set()
        _wait_for(lambda: titles(root, CID) == ["Canonical", "Receipted row"])

        if first == "the-sweep":
            assert write_intake_unknown.sweep_claims(root) == 1
            assert [row["state"] for row in _rows(root)] == ["applied"]
        else:
            _slow_save(root, "receipt-claim-commits-late")
            assert [row["state"] for row in _rows(root)] == ["applied"]
    finally:
        release.set()
        write_intake.stop(root)

    assert titles(root, CID) == ["Canonical", "Receipted row"]


def test_a_read_is_held_for_a_save_before_and_after_its_caller_leaves_with_a_receipt(
    service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The interim choice of design D9: the receipt says the outcome comes "on your next call", and a Records read
    carries no block that names the save before task 6.1. So the read still waits, and ends `QUERY_BUSY`, while the
    save runs, before and after its caller left with the receipt, and then sees the save once it ends."""
    from concurrent.futures import ThreadPoolExecutor

    from evermatter.collection_store import runtime

    root, server = service.root, runtime._server(service.root)
    read_arguments = dict(action="query", collection=CID, columns=["title"], limit=10)

    def read():
        token = request_budget.set_current(
            request_budget.RequestBudget(seconds=request_budget.DELIVERY_RESERVE_SECONDS + 0.3))
        try:
            return call(root, "record_memory", **read_arguments)
        finally:
            request_budget.reset_current(token)

    write_intake.start(root)
    release = _hold_the_append(monkeypatch)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            saving = pool.submit(_slow_save, root, "read-meets-receipt")
            # Queued behind other store-thread work counts too: the read waits for a queued client save as for a running one.
            _wait_for(lambda: any(r is not None and r.client_write for r in (server._running, *server._requests)))
            with pytest.raises(OpError) as before:
                read()  # the save's caller has not been answered
            receipt = saving.result(timeout=15)
            assert receipt["queued_write"]["ref"].startswith(write_intake.REF_PREFIX)
            assert not release.is_set()  # the save still runs on the store thread
            with pytest.raises(OpError) as after:
                read()  # the caller left with the receipt
            release.set()
            _wait_for(lambda: [row["state"] for row in _rows(root)] == ["applied"])
            served = read()
    finally:
        release.set()
        write_intake.stop(root)

    assert before.value.code == after.value.code == "QUERY_BUSY", (before.value, after.value)
    assert [row["title"] for row in served["rows"]] == ["Canonical", "Receipted row"]
