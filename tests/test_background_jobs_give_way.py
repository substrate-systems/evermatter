"""Background jobs give way to a recall that is in flight.

After a service start and after writes, background threads took the interpreter from the thread of a
recall, and the recall ran out its budget. Each test runs a job's real entry point on a small vault while
a probe thread stands for the recall: it holds `foreground_priority.foreground()` and runs a fixed loop of
short SQLite calls, which loses the interpreter to any thread that does not yield. The probe's wall time
beside the job must stay close to its quiet time, and the job must still finish with its normal result.
"""

from __future__ import annotations

import sqlite3
import statistics
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_importer import StoreThread
from test_vault_store_migration import vault  # noqa: F401

from evermatter import (
    artifact_lifecycle,
    foreground_priority,
    lexstore,
    media_engines,
    media_jobs,
    media_processing,
    media_worker,
    original_pool,
    server_runtime,
)
from evermatter.collection_store import connection
from evermatter.vault_store import derivation, migrate, mode, rederive, write

#: How much longer the probe may take beside the job than alone. A job that yields leaves the probe its
#: own thread's time; one that does not shares the interpreter with it, which doubles or worse.
SLOWDOWN = 1.5
#: The probe's length in short SQLite calls: under a tenth of a second on an idle interpreter.
PROBE_CALLS = 80_000
#: The derivation test's longer probe, about half a second. A batch's last stretch (the lineage and scope
#: writes, then the commit) and a slow page do not yield, and run to a tenth of a second or more: a probe
#: shorter than one such stretch can fall wholly inside it and miss the 1.5x bound that the job meets
#: everywhere else.
DERIVATION_PROBE_CALLS = 500_000
#: Notes that the derivation test owes: enough that the job outlasts three of its probes under load.
DERIVED_NOTES = 1200
#: Notes in the media test's vault: enough that the bound-originals walk outlasts the probe.
NOTES = 9000
#: Notes in the scan test's vault: enough that the scan's two walks outlast the probe.
SCAN_NOTES = 20000


def _probe(calls: int = PROBE_CALLS) -> float:
    """Seconds that a recall-like thread takes for ``calls`` short SQLite calls, as a foreground request."""
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE t (a INTEGER)")
    connection.execute("INSERT INTO t VALUES (1)")
    with foreground_priority.foreground():
        started = time.perf_counter()
        for _ in range(calls):
            connection.execute("SELECT a FROM t").fetchone()
        return time.perf_counter() - started


def _quiet_seconds(calls: int = PROBE_CALLS) -> float:
    """The probe's median time alone: the same statistic as beside the job, so jitter does not tilt the ratio."""
    _probe(calls)
    return statistics.median(_probe(calls) for _ in range(5))


def _beside(
    job: Callable[[], object], begun: threading.Event, calls: int = PROBE_CALLS,
) -> tuple[float, bool, threading.Thread]:
    """Start ``job`` on a thread and, once it has begun, time the probe three times beside it.

    Returns the median probe seconds of the runs that the job outlasted, whether the job outlasted all
    three (else the probe measured nothing, and the test fails on that), and the job's thread for the
    caller to join. The median lets one run that a busy runner slowed fall away. The best of the three
    would not do: a job that holds the interpreter holds it for a burst, and a probe that starts after
    the burst runs as fast as a quiet one, so the best of three hides the very job under test.
    """
    thread = threading.Thread(target=job, name="job-under-test", daemon=True)
    thread.start()
    assert begun.wait(30), "the job did not begin"
    runs = []
    for _ in range(3):
        seconds = _probe(calls)
        if not thread.is_alive():
            break
        runs.append(seconds)
    return (statistics.median(runs) if runs else 0.0), len(runs) == 3, thread


def _assert_gives_way(quiet: float, beside: float, still_running: bool) -> None:
    assert still_running, "the job ended before the probe did, so the probe measured nothing"
    assert beside <= SLOWDOWN * quiet, (
        f"the probe took {beside:.2f} s beside the job against {quiet:.2f} s alone "
        f"({beside / quiet:.1f}x, allowed {SLOWDOWN}x)"
    )


def _governed_notes(count: int) -> tuple[write.PagePut, ...]:
    """``count`` linked notes of some length: pages whose derivation and corpus build take real CPU."""
    return tuple(
        write.PagePut(
            f"Knowledge Base/Notes/Bulk-{index:04d}.md",
            f"---\ntitle: Bulk {index}\ntype: note\n---\n\nSee [[Bulk {index + 1}]] and [[Bulk 0]]. ".encode()
            + b"word " * 200,
        )
        for index in range(count)
    )


@pytest.fixture
def stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A vault root whose store is in store mode and holds no page: the smallest store that derives."""
    root = tmp_path / "stored-vault"
    (root / "Knowledge Base").mkdir(parents=True)
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            tx.execute(
                "INSERT INTO store_mode(id, mode, revision, changed_at, release) VALUES (1, 'store', 5, 'now', 'test')"
            )
            migrate.create_owner_schema(tx)
            lexstore.create_catalogue_schema(tx)
            lexstore.stamp_catalogue_schema(tx)
            rederive.record_derived_from_files(tx, 5)
    # The state manifest that a real migration writes is another suite's subject.
    monkeypatch.setattr(mode, "store_mode_for_reads", lambda _root: True)
    return root


@pytest.fixture
def store_thread(stored: Path):
    thread = StoreThread(stored)
    yield thread
    thread.close()


def _owed(root: Path) -> int:
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return reader.execute("SELECT count(*) FROM store_derivation_queue").fetchone()[0]


def test_the_startup_media_reconcile_gives_way_to_a_recall(
    vault: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811 - the imported fixture
) -> None:
    """The start-up reconcile walks every governed binary and writes its sidecar and job."""
    monkeypatch.setenv(media_engines.RUNTIME_DISABLE_ENV, "1")  # no worker: the reconcile alone runs
    # A pooled vault binds each original to its note, which is the walk over a vault's notes that took the time.
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(vault)
    notes = vault / "Knowledge Base" / "Notes"
    notes.mkdir(parents=True, exist_ok=True)
    for index in range(NOTES):
        (notes / f"note-{index:04d}.md").write_text(
            f"---\ntitle: Note {index}\ntype: note\n---\nBody {index}\n", encoding="utf-8"
        )
    audio = vault / "Knowledge Base" / "Evidence" / "Audio"
    audio.mkdir(parents=True, exist_ok=True)
    names = [f"clip-{index:03d}.m4a" for index in range(4)]
    for name in names:
        (audio / name).write_bytes(b"\x00\x00\x00\x18ftypM4A " + name.encode())
    quiet = _quiet_seconds()
    begun, stop = threading.Event(), foreground_priority.StopEvent()

    def job() -> None:
        begun.set()
        server_runtime._start_media_worker(vault, stop=stop)

    beside, still_running, thread = _beside(job, begun)
    thread.join(60)
    assert not thread.is_alive(), "the reconcile did not finish"
    # The slower of the quiet times from before and after the job: a runner that got busier meanwhile
    # slows the probe in both places, and is not the job's doing.
    _assert_gives_way(max(quiet, _quiet_seconds()), beside, still_running)
    assert {Path(row["sidecar_path"]).name for row in media_jobs.status(vault)["jobs"]} == {
        f"{name}.md" for name in names
    }


def test_the_startup_media_scan_gives_way_to_a_recall(
    vault: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811 - the imported fixture
) -> None:
    """The start-up scan walks every managed file and every unplaced original to queue owed media work.

    The vault has no original pool, so the walks' own per-file yields carry the test: the pool's binding walk
    yields on its own and is the reconcile test's subject.
    """
    notes = vault / "Knowledge Base" / "Notes"
    notes.mkdir(parents=True, exist_ok=True)
    for index in range(SCAN_NOTES):
        (notes / f"note-{index:05d}.md").write_text(f"---\ntitle: Note {index}\n---\nBody {index}\n", encoding="utf-8")
    worker = media_worker.MediaWorker(vault)
    monkeypatch.setattr(worker, "start", lambda: None)  # the scan alone: no supervisor claims jobs
    monkeypatch.setattr(server_runtime, "_create_media_worker", lambda _root: worker)
    # The reconcile before the scan has its own test above; here it would share the probe with the scan.
    monkeypatch.setattr(media_processing, "reconcile_all_media", lambda *_args, **_kwargs: None)
    quiet = _quiet_seconds()
    begun, stop = threading.Event(), foreground_priority.StopEvent()

    def job() -> None:
        begun.set()
        assert server_runtime._start_media_worker(vault, stop=stop) is worker

    beside, still_running, thread = _beside(job, begun)
    thread.join(60)
    assert not thread.is_alive(), "the scan did not finish"
    _assert_gives_way(max(quiet, _quiet_seconds()), beside, still_running)


def test_a_derivation_turn_gives_way_to_a_recall(stored: Path, store_thread: StoreThread, monkeypatch: pytest.MonkeyPatch) -> None:
    """A store-thread turn derives the rows that commits owe, a batch to a transaction, between two requests."""
    with monkeypatch.context() as parked:
        # A commit's own drain would derive at once; the intents stay queued for the turn under test.
        parked.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        store_thread.run(lambda w: write.commit(w, write.StoreChange(write.Origin.GOVERNED, "bulk", puts=_governed_notes(DERIVED_NOTES))))
    quiet = _quiet_seconds(DERIVATION_PROBE_CALLS)
    begun, drained = threading.Event(), []

    def turn(writer) -> None:
        drained.append(derivation.drain(stored, writer, deadline=time.monotonic() + 300))

    def job() -> None:
        begun.set()
        store_thread.run(turn)

    beside, still_running, thread = _beside(job, begun, DERIVATION_PROBE_CALLS)
    thread.join(120)
    assert not thread.is_alive(), "the derivation did not finish"
    _assert_gives_way(max(quiet, _quiet_seconds(DERIVATION_PROBE_CALLS)), beside, still_running)
    assert not drained[0].stopped and not drained[0].failed
    assert _owed(stored) == 0, "every owed page was derived"


def test_a_shutdown_during_the_media_reconcile_keeps_the_started_worker(
    vault: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811 - the imported fixture
) -> None:
    """A stop ends the reconcile and the scan only: the worker that started still belongs to the runtime, which stops it."""
    activation = server_runtime.LocalRuntimeActivation(vault)
    scanned = []

    class Worker:
        def start(self) -> None:
            pass

        def requeue_runtime_blocks(self) -> None:
            pass

        def scan_pending(self, stop: threading.Event | None = None) -> None:
            scanned.append(True)
            # The shutdown lands while the start-up scan walks, which ends the walk at its next yield.
            activation._shutdown.set()
            with foreground_priority.bulk(stop=stop):
                foreground_priority.yield_in_bulk()

    worker = Worker()
    monkeypatch.setattr(server_runtime, "_create_media_worker", lambda _root: worker)
    monkeypatch.setattr("evermatter.face_scan.start_backfill", lambda _root: None)
    activation._start_media_worker(vault)
    activation.media_discovery.join(timeout=30)
    assert scanned and not activation.media_discovery.is_alive()
    assert activation.media_worker is worker
