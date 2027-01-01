"""The same call again, for a row whose collection is named by its title.

The dispatcher claims such a call under the collection's path. The intake looked for a claim under the title and found
none, so it settled a landed save through a claim that did not exist, or queued it a second time.
"""

from __future__ import annotations

import contextlib
import sqlite3
import time
from pathlib import Path

import pytest
import test_collection_store_service
from test_collection_store_service import CID, call, manifest_text, sqlite_text, titles
from test_save_answer_receipt import _hold_the_append, _slow_save

from evermatter import write_intake, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store.writer import CollectionWriter

service = test_collection_store_service.service

TITLED = sqlite_text(manifest_text().replace("title: Work", "title: Tide log"))
SAVE = dict(action="append", collection="Tide log", item={"title": "Tide gauge"}, why="an invented row")
KEYS = pytest.mark.parametrize("key", [
    pytest.param({"idempotency_key": "the-gauge"}, id="with-key"),
    pytest.param({"implicit_idempotency_scope": "principal:session-a"}, id="without-key")])


def _claims(change: str) -> int:
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        return conn.execute(f"{change} WHERE key = (SELECT key FROM mutations ORDER BY updated_at DESC LIMIT 1)").rowcount


#: What the store says when it did not save, and when nobody can tell.
REFUSED = {"not-landed": OpError("AN_INVENTED_RULE", "the row breaks a rule", "Change it.", details={"committed": False}),
           "unknown": OpError("MUTATION_OUTCOME_UNKNOWN", "the store stopped", details={"status": "uncertain", "committed": None})}


def _first_try(root: Path, monkeypatch: pytest.MonkeyPatch, key: dict, end: str) -> None:
    """One try whose claim ended so."""
    if end in REFUSED:
        def stop(*_args, **_kwargs):
            raise REFUSED[end]

        with monkeypatch.context() as stopped, contextlib.suppress(OpError):
            stopped.setattr(CollectionWriter, "append_record", stop)
            call(root, "record_memory", **key, **SAVE)
            _quiet(root)
    else:
        assert call(root, "record_memory", **key, **SAVE)["outcome"] == "committed"
    if end == "reply-lost":  # as `_reconcile_row` ends the claim of a save whose process died before its answer
        assert _claims("UPDATE mutations SET state = 'committed_uncertain', result = NULL, owner = NULL") == 1
    assert titles(root, CID).count("Tide gauge") == (end not in REFUSED)


def _unconfirmed(root: Path) -> list[tuple]:
    """The rows of the intake that tell a person of a save that is not confirmed."""
    if not write_intake.store_path(root).exists():
        return []
    with sqlite3.connect(write_intake.store_path(root)) as conn:
        return conn.execute("SELECT state, error_code FROM intake WHERE state = 'failed' AND superseded_at IS NULL").fetchall()


def _quiet(root: Path) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if not write_intake.store_path(root).exists():
            return
        with sqlite3.connect(write_intake.store_path(root)) as conn:
            if not conn.execute("SELECT count(*) FROM intake WHERE state IN ('queued', 'applying')").fetchone()[0]:
                return
        time.sleep(0.05)
    raise AssertionError("the queue never emptied")


@pytest.mark.parametrize("service", [TITLED], indirect=True, ids=["titled"])
@KEYS
@pytest.mark.parametrize("end", ["reply-kept", "reply-lost", "unknown", "not-landed"])
@pytest.mark.parametrize("queue", ["empty", "waits"])
def test_the_same_call_again_is_saved_once_and_told_the_truth(
        service, monkeypatch: pytest.MonkeyPatch, key: dict, end: str, queue: str) -> None:
    root = service.root
    write_intake.start(root)
    try:
        _first_try(root, monkeypatch, key, end)
        if queue == "waits":
            monkeypatch.setattr(write_intake.Drainer, "has_backlog", lambda _self: True)
        again = call(root, "record_memory", **key, **SAVE)
        _quiet(root)
    finally:
        write_intake.stop(root)

    assert titles(root, CID).count("Tide gauge") == 1
    assert _unconfirmed(root) == []
    if end not in REFUSED:
        assert again["user_summary"].startswith("Saved"), again
    if end == "reply-lost":  # no answer is left to name the row, so the caller hears it by the name they gave
        assert "Tide gauge" in again["user_summary"], again


@pytest.mark.parametrize("service", [TITLED], indirect=True, ids=["titled"])
def test_a_receipt_written_while_the_store_works_names_the_claim_that_runs(service, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a receipt that, after a restart, runs the save a second time beside the claim that made it."""
    root = service.root
    monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", "2000")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", "3000")
    write_intake.start(root)
    assert titles(root, CID).count("Tide gauge") == 0  # the store is warm, so it takes the save within the wait
    release = _hold_the_append(monkeypatch)
    try:
        assert _slow_save(root, "the-gauge", SAVE)["state"] == "queued"
        with sqlite3.connect(write_intake.store_path(root)) as conn:
            receipts = conn.execute("SELECT replay_key, replay_digest FROM intake").fetchall()
        with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
            running = conn.execute("SELECT key, digest FROM mutations WHERE state = 'executing'").fetchall()
        assert len(running) == 1 and receipts == running
    finally:
        release.set()
        _quiet(root)
        write_intake.stop(root)

    assert titles(root, CID).count("Tide gauge") == 1
