"""Background jobs give way to a recall that is in flight.

After a service start and after writes, background threads took the interpreter from the thread of a
recall, and the recall ran out its budget. Each test runs a job's real entry point on a small vault while
a probe thread stands for the recall: it holds `foreground_priority.foreground()` and runs a fixed loop of
short SQLite calls, which loses the interpreter to any thread that does not yield. The probe's wall time
beside the job must stay close to its quiet time, and the job must still finish with its normal result.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_importer import StoreThread
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored as migrated_store  # noqa: F401

from evermatter import (
    artifact_lifecycle,
    foreground_priority,
    lexstore,
    media_engines,
    media_jobs,
    original_pool,
    readiness,
    runtime_resources,
    semantic_contract,
    server_runtime,
    warmup,
)
from evermatter.collection_store import connection
from evermatter.vault_store import derivation, migrate, mode, rederive, write

#: How much longer the probe may take beside the job than alone. A job that yields leaves the probe its
#: own thread's time; one that does not shares the interpreter with it, which doubles or worse.
SLOWDOWN = 1.5
#: The probe's length in short SQLite calls: about half a second on an idle interpreter.
PROBE_CALLS = 600_000
#: Notes in the media test's vault: enough that the bound-originals walk outlasts the probe.
NOTES = 3000


def _probe() -> float:
    """Seconds that a recall-like thread takes for a fixed run of short SQLite calls, as a foreground request."""
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE t (a INTEGER)")
    connection.execute("INSERT INTO t VALUES (1)")
    with foreground_priority.foreground():
        started = time.perf_counter()
        for _ in range(PROBE_CALLS):
            connection.execute("SELECT a FROM t").fetchone()
        return time.perf_counter() - started


def _quiet_seconds() -> float:
    _probe()
    return min(_probe() for _ in range(3))


def _beside(job: Callable[[], object], begun: threading.Event) -> tuple[float, bool, threading.Thread]:
    """Start ``job`` on a thread and, once it has begun, time the probe.

    Returns the probe's seconds, whether the job still ran when the probe ended (else the probe measured
    nothing, and the test fails on that), and the job's thread for the caller to join.
    """
    thread = threading.Thread(target=job, name="job-under-test", daemon=True)
    thread.start()
    assert begun.wait(30), "the job did not begin"
    seconds = _probe()
    return seconds, thread.is_alive(), thread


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
        with foreground_priority.cancellable(stop):
            server_runtime._start_media_worker(vault)

    beside, still_running, thread = _beside(job, begun)
    thread.join(60)
    assert not thread.is_alive(), "the reconcile did not finish"
    _assert_gives_way(quiet, beside, still_running)
    assert {Path(row["sidecar_path"]).name for row in media_jobs.status(vault)["jobs"]} == {
        f"{name}.md" for name in names
    }


def test_the_warm_up_semantic_step_gives_way_to_a_recall(
    migrated_store: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811 - the imported fixture
) -> None:
    """A store-mode warm-up builds the shared corpus before writes reopen; a recall beside it must not wait.

    The corpus build needs the vault that a real migration leaves (its configuration census), which the
    bare store of the other tests lacks.
    """
    stored = migrated_store
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)  # the suite turns the cache off
    store_thread = StoreThread(stored)
    try:
        store_thread.run(
            lambda w: write.commit(w, write.StoreChange(write.Origin.GOVERNED, "bulk", puts=_governed_notes(1500)))
        )
    finally:
        store_thread.close()
    quiet = _quiet_seconds()
    readiness.reset()
    begun = threading.Event()
    warming: list[int] = []
    real = semantic_contract.warm_corpus_context

    def corpus_build(root: Path) -> None:
        if threading.get_ident() in warming:
            begun.set()
        return real(root)

    monkeypatch.setattr(semantic_contract, "warm_corpus_context", corpus_build)

    def job() -> None:
        warming.append(threading.get_ident())
        readiness.begin_warm()
        with foreground_priority.cancellable(None), runtime_resources.model_work("bulk", cancel_event=None):
            warmup.warm_all(stored)

    beside, still_running, thread = _beside(job, begun)
    thread.join(120)
    assert not thread.is_alive(), "the warm-up did not finish"
    _assert_gives_way(quiet, beside, still_running)
    assert readiness.is_ready("semantic_corpus"), "the semantic step finished and marked itself ready"


def test_a_derivation_turn_gives_way_to_a_recall(stored: Path, store_thread: StoreThread, monkeypatch: pytest.MonkeyPatch) -> None:
    """A store-thread turn derives the rows that commits owe, a batch to a transaction, between two requests."""
    with monkeypatch.context() as parked:
        # A commit's own drain would derive at once; the intents stay queued for the turn under test.
        parked.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        store_thread.run(lambda w: write.commit(w, write.StoreChange(write.Origin.GOVERNED, "bulk", puts=_governed_notes(800))))
    quiet = _quiet_seconds()
    begun, drained = threading.Event(), []

    def turn(writer) -> None:
        drained.append(derivation.drain(stored, writer, deadline=time.monotonic() + 300))

    def job() -> None:
        begun.set()
        store_thread.run(turn)

    beside, still_running, thread = _beside(job, begun)
    thread.join(120)
    assert not thread.is_alive(), "the derivation did not finish"
    _assert_gives_way(quiet, beside, still_running)
    assert not drained[0].stopped and not drained[0].failed
    assert _owed(stored) == 0, "every owed page was derived"
