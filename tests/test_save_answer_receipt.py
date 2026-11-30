"""A save whose store request outlives the ceiling answers "Not confirmed yet" with an open receipt.

The receipt is written before the store request is marked abandoned. A late commit settles it as applied; a late
uncommitted refusal is left to the drainer's replay under the original identity; while the request still runs here,
the receipt holds the head of the drainer's queue.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

import pytest
import test_collection_store_service
from test_collection_store_service import CID, LATER, call, titles

from exomem import request_budget, write_intake
from exomem.cli_ops import OpError
from exomem.collection_store.writer import CollectionWriter

service = test_collection_store_service.service

_APPEND = dict(action="append", collection=CID, item={"title": "Receipted row"}, item_key=LATER, why="receipt")
_SUMMARY = "Not confirmed yet: Evermatter is still finishing this save and will tell you the outcome on your next call."


@pytest.fixture(autouse=True)
def _ceiling(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    request.getfixturevalue("service")  # the store's own setup saves run before the ceiling applies
    monkeypatch.setenv("EXOMEM_SYNCHRONOUS_SAVE_ANSWER", "1")
    monkeypatch.setenv("EXOMEM_SAVE_ANSWER_BUDGET_MS", "300")
    monkeypatch.setenv("EXOMEM_SAVE_ANSWER_CEILING_MS", "1000")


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


def test_a_late_uncommitted_refusal_leaves_the_receipt_to_the_drainers_replay(
    service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The request's own refusal settles nothing and keeps nothing: the replay under the same identity ends the row."""
    root = service.root
    write_intake.start(root)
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
