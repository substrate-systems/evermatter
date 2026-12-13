"""The store thread's bound on the WAL while a reader's snapshot is open (OpenSpec make-vault-store-canonical 2.13).

A read snapshot that stays open keeps every later commit in the WAL: no copy can reset it past that
reader. The store thread says which snapshot is the oldest, and empties the WAL as soon as none
holds it.
"""

# Imported fixtures are requested by the tests.
# ruff: noqa: F811

from __future__ import annotations

import threading
import time

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_served import NOTES, commit, derived, store_thread

from evermatter import metrics, writer_lease
from evermatter.collection_store import connection, runtime
from evermatter.vault_store import mode as store_mode
from evermatter.vault_store import read, write

LIMIT = 12  # frames, so that a dozen small commits pass it
PAGE_BYTES = 4096


@pytest.fixture(autouse=True)
def _small_limit(monkeypatch):
    monkeypatch.setattr(runtime, "CHECKPOINT_WAL_PAGES", LIMIT)
    monkeypatch.setattr(runtime, "WAL_RETRY_SECONDS", 0.05)
    yield
    writer_lease.reset_managers_for_tests()


def _wal_bytes(root) -> int:
    path = connection.store_path(root)
    wal = path.with_name(path.name + "-wal")
    return wal.stat().st_size if wal.exists() else 0


def _until(condition, what, seconds=30.0):
    deadline = time.monotonic() + seconds
    while not (found := condition()):
        assert time.monotonic() < deadline, what
        time.sleep(0.05)
    return found


def _wal_record(root):
    figure = store_mode.status(root).get("wal")
    return figure if isinstance(figure, dict) else None


def _last_checkpoint_frames():
    return next((entry["value"] for entry in metrics.snapshot()["gauges"]
                 if entry["name"] == "evermatter_store_wal_frames_last_copy"), None)


def _save_pages(root, count):
    for number in range(count):
        body = f"# Page {number}\n\n" + "".join(f"- [finding] Line {k} of page {number}.\n" for k in range(80))
        commit(root, puts=(write.PagePut(f"{NOTES}/Bound {number}.md", body.encode()),))
    derived(root)


def test_the_wal_returns_under_its_limit_and_the_file_shrinks_once_the_reader_that_held_it_closes(stored):
    opened, release = threading.Event(), threading.Event()

    def slow_reader():
        with read.request_snapshot(stored, holder="slow_tool"):
            opened.set()
            release.wait(60)

    reader = threading.Thread(target=slow_reader)
    with store_thread(stored):
        reader.start()
        try:
            assert opened.wait(30), "the reader did not open its snapshot"
            _save_pages(stored, 12)
            waiting = _until(
                lambda: (record := _wal_record(stored)) and record["pending_frames"] > LIMIT and record,
                "status never reported frames waiting past the limit",
            )
            measured = _last_checkpoint_frames()
            held_size = _wal_bytes(stored)
        finally:
            release.set()
            reader.join(30)
        _until(
            lambda: _wal_bytes(stored) <= LIMIT * PAGE_BYTES,
            "the WAL file stayed over its limit after the reader closed",
        )
        cleared = _until(
            lambda: (record := _wal_record(stored)) and record["pending_frames"] <= LIMIT and record,
            "status kept reporting frames waiting past the limit",
        )
        final_measurement = _last_checkpoint_frames()

    assert waiting["oldest_pin"] == "slow_tool" and waiting["limit_frames"] == LIMIT
    assert measured is not None and measured > LIMIT
    assert held_size > LIMIT * PAGE_BYTES
    assert cleared["oldest_pin"] is None
    assert final_measurement is not None and final_measurement <= LIMIT


def test_a_store_that_no_reader_holds_never_reports_frames_waiting(stored):
    with store_thread(stored):
        _save_pages(stored, 12)
        # A turn ends with its WAL check, so the second request is served after the first one's check.
        server = runtime._SERVERS[stored.resolve()]
        server.call(lambda: None)
        server.call(lambda: None)

    assert store_mode.status(stored)["wal"] is None


def test_a_restarted_store_thread_clears_the_frames_that_the_stopped_one_reported(stored):
    opened, release = threading.Event(), threading.Event()

    def slow_reader():
        with read.request_snapshot(stored, holder="slow_tool"):
            opened.set()
            release.wait(60)

    reader = threading.Thread(target=slow_reader)
    reader.start()
    try:
        with store_thread(stored):
            assert opened.wait(30), "the reader did not open its snapshot"
            _save_pages(stored, 12)
            _until(
                lambda: (record := _wal_record(stored)) and record["pending_frames"] > LIMIT and record,
                "status never reported frames waiting past the limit",
            )
        # The store thread has stopped while the reader still holds the frames.
    finally:
        release.set()
        reader.join(30)

    with store_thread(stored):
        _save_pages(stored, 1)
        # A turn ends with its WAL check, so the later requests are served after the first one's check.
        server = runtime._SERVERS[stored.resolve()]
        server.call(lambda: None)
        server.call(lambda: None)
        cleared = _until(
            lambda: (record := _wal_record(stored)) and record["pending_frames"] <= LIMIT and record,
            "status kept reporting the frames that the stopped store thread left waiting",
        )

    assert cleared["oldest_pin"] is None


def test_a_writer_retired_during_the_store_threads_wal_check_stays_open_for_its_read(
    stored, monkeypatch
):
    # An export, an admission or a stop's flush retires the writer from another thread. A close that
    # lands while the store thread reads that writer's connection can crash the whole process.
    from evermatter.vault_store import wal_record

    real, test_thread = wal_record.read, threading.get_ident()
    reading, resume, outcome = threading.Event(), threading.Event(), {}

    def paused_read(conn):
        if threading.get_ident() == test_thread or reading.is_set():
            return real(conn)
        reading.set()
        assert resume.wait(30)
        try:
            outcome["record"] = real(conn)
        except Exception as error:
            outcome["error"] = error
            raise
        return outcome["record"]

    monkeypatch.setattr(wal_record, "read", paused_read)
    with store_thread(stored):
        server = runtime._SERVERS[stored.resolve()]
        # A served request opens the writer, and the turn's WAL check reads its record first.
        request = threading.Thread(target=server.call, args=(lambda: None,), daemon=True)
        request.start()
        assert reading.wait(30), "the store thread never read its WAL record"
        server.runtime.retire_idle_handle()
        resume.set()
        request.join(30)
        _until(lambda: outcome, "the store thread's read never finished")

    assert "error" not in outcome, outcome.get("error")


def test_a_long_copy_does_not_close_the_reader_gate(stored, monkeypatch, tmp_path):
    # A replica copy holds one snapshot for the whole copy. A truncating attempt cannot finish past it,
    # and each attempt closes the gate to new reads, so the store thread copies passively meanwhile.
    from evermatter.collection_store import snapshot

    copying, release, outcome = threading.Event(), threading.Event(), {}
    real_fill = snapshot._collection_fill

    def held_fill(source_path):
        fill = real_fill(source_path)

        def held(destination, check, paced_check):
            def check_then_hold():
                check()  # the fill checks here with its snapshot of the live store open
                copying.set()
                assert release.wait(60)

            fill(destination, check_then_hold, paced_check)

        return held

    monkeypatch.setattr(snapshot, "_collection_fill", held_fill)
    attempts = []
    real_frames = connection.WriterConnection.checkpoint_frames

    def spied_frames(self, *, passive=False):
        attempts.append((passive, copying.is_set() and not release.is_set()))
        return real_frames(self, passive=passive)

    monkeypatch.setattr(connection.WriterConnection, "checkpoint_frames", spied_frames)

    def copy():
        try:
            with snapshot.staged_collection_snapshot(stored, directory=tmp_path, deadline=time.monotonic() + 120):
                pass
        except BaseException as error:  # noqa: BLE001 - the test reads it
            outcome["error"] = error

    copier = threading.Thread(target=copy)
    with store_thread(stored):
        copier.start()
        try:
            assert copying.wait(30), "the copy never reached its fill"
            _save_pages(stored, 12)
            waiting = _until(
                lambda: (record := _wal_record(stored)) and record["pending_frames"] > LIMIT and record,
                "status never reported frames waiting past the limit",
            )
            held_turns = len([attempt for attempt in attempts if attempt[1]])
            # Several retry intervals pass while the copy holds its snapshot.
            _until(lambda: len([attempt for attempt in attempts if attempt[1]]) >= held_turns + 3,
                   "the store thread stopped copying the WAL while the copy ran")
            with read.request_snapshot(stored, holder="probe"):
                pass
            held_attempts = [passive for passive, held in attempts if held]
        finally:
            release.set()
            copier.join(60)
        _until(lambda: _wal_bytes(stored) <= LIMIT * PAGE_BYTES,
               "the WAL file stayed over its limit after the copy ended")

    assert "error" not in outcome, outcome.get("error")
    assert waiting["oldest_pin"] == snapshot.COPY_HOLDER
    assert held_attempts and all(held_attempts), "a truncating attempt ran while the copy held its snapshot"
    assert any(not passive for passive, held in attempts if not held), "no truncating copy ran after the copy"
