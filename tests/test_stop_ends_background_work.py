"""Background work ends early when a stop of the service waits for it.

An update of the installed service stops the worker, and the stop waits until no background work holds a permit.
Each test starts one real piece of work in a worker with a reservation, holds it at a known point, and lets a stop
arrive there. Work that only fills memory gives up; work that writes ends after the commit it is making.
"""
# The imported fixtures are requested by the tests.
# ruff: noqa: F811

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np
import pytest
from test_lexical_deferred_upsert import _wait_for_flight_end, live_catalogue  # noqa: F401
from test_recall_cold_corpus_matrix import (  # noqa: F401
    _OTHER_PAGE,
    _settle,
    _unit_vector,
    _vector_lane,
    managed_vault,
)
from test_vector_search_deadline import cell  # noqa: F401

from evermatter import (
    embedding_index,
    embeddings,
    foreground_priority,
    freshness,
    lexstore,
    managed_stop,
    passage_terms,
    readiness,
    server_runtime,
)
from evermatter.governance.principal import owner_principal, request_scope

#: How long a stop waits here. Work that ends early ends far inside it; only work that does not outlasts it.
STOP_SECONDS = 15.0
#: How long held work waits for the stop to reach it. A worker that never tells its work runs into this.
HOLD_SECONDS = 5.0


@pytest.fixture
def reserve(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Callable[..., managed_stop.StopDrain]:
    """Make this process a worker with a stop reservation, and return the stop that waits for it."""

    def build(vault: Path | None = None) -> managed_stop.StopDrain:
        runtime = tmp_path_factory.mktemp("managed")
        worker = managed_stop.register_worker(
            runtime / managed_stop.WORKER_SOCKET_NAME,
            repair_key="" if vault is None else managed_stop._lexical_repair_key(vault),
        )
        monkeypatch.setattr(managed_stop, "_worker_reservation", managed_stop.WorkerReservation(
            runtime, worker, managed_stop.boot_identity(), managed_stop.control_group(worker.pid),
        ))
        return managed_stop.StopDrain(runtime, worker, seconds=STOP_SECONDS)

    return build


def _hold_until_the_stop(stop: threading.Event | None) -> None:
    if stop is None:
        time.sleep(HOLD_SECONDS)
    else:
        assert stop.wait(HOLD_SECONDS * 6)


@contextlib.contextmanager
def _load_parked_behind_a_request(monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """Keep one request in flight, so a matrix load parks at its first yield; the event says that it has."""
    parked, park = threading.Event(), foreground_priority._park

    def parking(*args, **kwargs):
        parked.set()
        return park(*args, **kwargs)

    with monkeypatch.context() as held:
        held.setattr(embedding_index, "MATRIX_LOAD_YIELD_ROWS", 1)
        # A pass waits for as long as the request runs, not only for its share of the time.
        held.setattr(foreground_priority, "_wait_limit", lambda *_args: HOLD_SECONDS * 20)
        held.setattr(foreground_priority, "_park", parking)
        with foreground_priority.foreground():
            yield parked


def _behind_another_writer(index: embeddings.EmbeddingIndex, vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave the resident matrix too far behind to serve or to advance, so only a full read replaces it."""
    embeddings.EmbeddingIndex(vault).upsert_file(_OTHER_PAGE, ["later session"], _unit_vector()[None, :], 2.0)
    monkeypatch.setattr(embedding_index, "CATCHUP_MAX_PATHS", 0)


@pytest.mark.parametrize("resident", [False, True], ids=["cold", "resident"])
def test_a_matrix_load_that_waits_for_a_request_ends_when_a_stop_waits(
    managed_vault: Path, reserve, monkeypatch: pytest.MonkeyPatch, resident: bool,
) -> None:
    """Fails when the stop waits for the load, when the load leaves the resident matrix changed or marks a
    failure, when a search meanwhile answers otherwise than for a cold matrix, or when the next one after the
    stop is withdrawn starts no load."""
    index = embeddings.get_embedding_index(managed_vault)
    if resident:
        index.all_vectors()
        _behind_another_writer(index, managed_vault, monkeypatch)
    else:
        index.unload_cache()
    before = index._cache
    drain = reserve()

    with _load_parked_behind_a_request(monkeypatch) as parked:
        first = _vector_lane(managed_vault, "metabolism")
        assert parked.wait(30)
        stopped = drain.wait()
    try:
        assert not index._matrix_load.is_alive()
        assert index._cache is before
        assert not index.matrix_load_failed()
        during = _vector_lane(managed_vault, "metabolism curriculum")
        assert index._matrix_load is None, "a load would hold the stop that has begun"
    finally:
        os.close(stopped)
    after = _vector_lane(managed_vault, "curriculum")
    _settle(index)
    served = _vector_lane(managed_vault, "curriculum design")

    assert [(lane["status"], lane["reason"]) for lane in (first, during, after)] == [("warming", "matrix_warming")] * 3
    assert served["status"] == "participated"
    assert index._cache is not before


def test_a_matrix_load_goes_on_when_the_stop_ends_before_the_load_meets_it(
    managed_vault: Path, reserve, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails when a withdrawn stop still ends work that starts after it."""
    index = embeddings.get_embedding_index(managed_vault)
    index.unload_cache()
    drain = reserve()
    permit = managed_stop.claim_work()
    assert permit is not None
    drain.begin()
    _hold_until_the_stop(getattr(permit, "stop", None))
    drain.withdraw()
    loading = index.start_corpus_matrix_load()
    assert loading is not None
    loading.join(60)
    permit.close()

    assert _vector_lane(managed_vault, "metabolism")["status"] == "participated"


def test_a_warm_whose_load_ends_for_a_stop_is_started_again(
    managed_vault: Path, reserve, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The warm holds a permit while it waits for the load. Fails when it outlasts the stop's bound, or publishes
    that it finished, so nothing starts it again and an unattended install goes on with a cold matrix."""
    monkeypatch.delenv("EVERMATTER_DISABLE_WARMUP", raising=False)
    index = embeddings.get_embedding_index(managed_vault)
    index.unload_cache()
    drain = reserve()
    activation = server_runtime.LocalRuntimeActivation(managed_vault, deferred=True)

    with _load_parked_behind_a_request(monkeypatch) as parked:
        activation._start_matrix_warmup(managed_vault)
        assert parked.wait(30)
        stopped = drain.wait()
    os.close(stopped)
    held = readiness.matrix_warm_state()
    activation._start_matrix_warmup(managed_vault)
    activation.matrix_warmup.join(60)

    assert (held, readiness.matrix_warm_state()) == ("deferred", "finished")
    assert index._cache is not None


def test_a_statement_load_that_a_search_waits_for_is_read_once_while_a_stop_waits(
    cell, reserve, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails when the stop ends the load: the search then reads every row again, and the stop waits for that too."""
    made = cell(managed=False)
    vector = np.zeros(embeddings.VECTOR_DIM, dtype=np.float32)
    vector[0] = 1.0

    def search():
        with request_scope(owner_principal()):
            return made.index.search_semantic_units(vector, 20, validate=False)

    before = search()
    made.index.unload_cache()
    drain = reserve()
    held, told, threads, answers, stopped = threading.Event(), [], [], [], []
    load = made.index._load_unit_rows

    def held_load(*args):
        threads.append(threading.current_thread().name)
        told.append(foreground_priority.cancellation_event())
        held.set()
        work = managed_stop.work_stop()
        assert work is not None and work.wait(HOLD_SECONDS * 6)  # the stop waits by now
        return load(*args)

    monkeypatch.setattr(made.index, "_load_unit_rows", held_load)
    searching = threading.Thread(target=lambda: answers.append(search()), name="example-search")
    searching.start()
    assert held.wait(30)
    stopping = threading.Thread(target=lambda: stopped.append(drain.wait()), name="example-stop")
    stopping.start()
    stopping.join(60)
    searching.join(60)
    os.close(stopped[0])

    assert answers == [before]
    assert (threads, told) == (["exomem-unit-matrix-load"], [None])


def test_a_statement_catch_up_that_no_search_asked_for_gives_up_when_a_stop_waits(
    cell, reserve, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails when the catch-up after a save reads on while a stop waits for it."""
    made = cell(managed=False)
    vector = np.zeros(embeddings.VECTOR_DIM, dtype=np.float32)
    vector[0] = 1.0
    with request_scope(owner_principal()):
        made.index.search_semantic_units(vector, 20, validate=False)
    resident = made.index._unit_cache
    assert resident is not None
    drain = reserve()
    held, ended = threading.Event(), []

    def held_refresh(*_args, **_kwargs):
        held.set()
        _hold_until_the_stop(foreground_priority.cancellation_event())
        try:
            foreground_priority.check_stopped()
        except foreground_priority.BulkCancelled:
            ended.append(True)
            raise
        return False

    monkeypatch.setattr(made.index, "_refresh_unit_matrix", held_refresh)
    made.index._hand_off_unit_advance()
    assert held.wait(30)
    os.close(drain.wait())

    assert ended == [True]
    assert made.index._unit_cache is resident


def _terms(index: embeddings.EmbeddingIndex) -> list[tuple]:
    with contextlib.closing(index._connect()) as conn:
        return conn.execute(f"SELECT rowid, * FROM {passage_terms.TABLE} ORDER BY rowid").fetchall()


def test_a_terms_backfill_ends_after_its_batch_and_goes_on_from_there(
    managed_vault: Path, reserve, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails when the backfill writes on while a stop waits, or when the next one empties the tables and starts
    over, or keeps the terms of a page that was saved between the two."""
    index = embeddings.get_embedding_index(managed_vault)
    rows = 9
    pages = [f"Knowledge Base/Sources/Sessions/harbor-{n}.md" for n in range(rows)]
    for n, page in enumerate(pages):
        index.upsert_file(page, [f"harbor ledger {n}"], _unit_vector()[None, :], 2.0)
    with contextlib.closing(index._connect()) as conn:
        passage_terms.suspend(conn)
        conn.commit()
    monkeypatch.setattr(passage_terms, "BACKFILL_ROWS", 2)
    drain = reserve()
    held, written, write = threading.Event(), [], passage_terms._write

    def held_write(conn, batch):
        write(conn, batch)
        written.extend(row[0] for row in batch)
        if not held.is_set():
            held.set()
            _hold_until_the_stop(foreground_priority.cancellation_event())

    monkeypatch.setattr(passage_terms, "_write", held_write)
    backfill = index.prepare_passage_terms()
    assert backfill is not None and held.wait(30)
    stopped = drain.wait()
    try:
        assert not backfill.is_alive()
        kept = list(written)
        assert len(kept) == 2 and [row[0] for row in _terms(index)] == kept
        assert not index.passage_terms_failed()
        assert index.prepare_passage_terms() is None
    finally:
        os.close(stopped)
    index.upsert_file(pages[0], ["lighthouse roster"], _unit_vector()[None, :], 3.0)
    resumed = index.prepare_passage_terms()
    assert resumed is not None
    resumed.join(60)
    after = _terms(index)
    with contextlib.closing(index._connect()) as conn:
        assert passage_terms.covered(conn, passage_terms._meta_int(conn, "generation"))
        passage_terms.suspend(conn)
        conn.commit()
        assert passage_terms.backfill(conn, embedding_index.CHUNK_PATH_LOG)

    assert after == _terms(index), "a paused rebuild ends with the same terms as one in a single run"
    assert len(after) > rows - 1
    # The chunk that was replaced in between is the only one whose terms may be derived again.
    assert not set(kept[1:]) & set(written[len(kept):len(after) + 1])


@pytest.mark.parametrize("applies", [True, False], ids=["next-pass", "full-rebuild"])
def test_a_lexical_repair_ends_between_two_passes_and_keeps_what_is_queued(
    tmp_path: Path, reserve, monkeypatch: pytest.MonkeyPatch, live_catalogue, applies: bool,
) -> None:
    """Fails when the repair begins another pass or a full rebuild while a stop waits, or loses the queued page."""
    store, changed, _ = live_catalogue
    later = changed.with_name("later.md")
    drain = reserve(tmp_path)
    key = tmp_path.resolve()
    changed.write_text("# After\n\nfirstchange\n", encoding="utf-8")
    later.write_text("# Later\n\nsecondchange\n", encoding="utf-8")
    freshness.on_files_changed(tmp_path, changed=[changed, later])
    held, passes, rebuilds = threading.Event(), [], []
    retry, rebuild = store.retry_deferred_upsert, store.rebuild_atomic
    work_stop = getattr(managed_stop, "work_stop", lambda: None)

    def held_retry(paths):
        passes.append(sorted(path.name for path in paths))
        if held.is_set():
            return retry(paths)
        held.set()
        _hold_until_the_stop(work_stop())
        return retry(paths) if applies else False

    monkeypatch.setattr(store, "retry_deferred_upsert", held_retry)
    monkeypatch.setattr(store, "rebuild_atomic", lambda: rebuilds.append(1) or rebuild())
    lexstore.request_repair(tmp_path, deferred_paths=[changed])
    assert lexstore.retry_pending_repair(key)
    assert held.wait(30)
    lexstore.request_repair(tmp_path, deferred_paths=[later])
    stopped = drain.wait()
    try:
        assert passes == [["changed.md"]] and not rebuilds
        record = managed_stop.read_record(lexstore._managed_repair_record(key))
        assert record is not None, "the stop that follows needs the queued repair"
        assert record["lag_only"] is applies, "a page that could not be applied alone still needs the full rebuild"
    finally:
        os.close(stopped)

    assert lexstore.retry_pending_repair(key)
    assert _wait_for_flight_end(tmp_path)
    assert lexstore.search_bm25(tmp_path, "firstchange", k=3, scope="kb", repair=False)
    assert lexstore.search_bm25(tmp_path, "secondchange", k=3, scope="kb", repair=False)
