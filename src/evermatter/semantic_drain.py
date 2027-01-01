"""One service semantic dispatcher, with a reserved small caller and one bulk task.

Execution debt stays in semantic_upserts. DerivedDrain keeps component custody;
this owner publishes exact parents, then wakes that existing custody scheduler.
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import deferred_index, foreground_priority, mode, process_memory, runtime_resources

log = logging.getLogger(__name__)
SCAN_LIMIT = 64
TURN_LIMIT = 8
#: How many saves that waited for the bulk slot may take it before the sweep of older work has it again. One
#: recording can hold the slot for minutes, and a stream of saves must not keep it from the recordings for good.
SAVES_AHEAD_LIMIT = 16
#: Quick retries after a concurrent receipt moved a recovery's proof, before the idle poll takes over.
RECOVERY_CHANGED_RETRIES = 3
TURN_OVERHEAD_SECONDS = 1.0
IDLE_POLL_SECONDS = 30.0
RETRY_POLL_SECONDS = 1.0
MIN_WAKE_SECONDS = 0.05
PROOF_LIMIT = 64
# On an overloaded machine three parts rest to one part work leave most of the time to the person's own programs;
# the limit keeps a very long turn from putting off the next one for hours. It is below the 15 minutes after which an
# unused model is unloaded, so a rest does not make the next turn load the model again.
OVERLOAD_REST_FACTOR = 3.0
OVERLOAD_REST_MAX_SECONDS = 10 * 60.0
_LOCK = threading.Lock()
_ACTIVE: dict[str, SemanticDrain] = {}
_STORE_ACTIVE: dict[str, StoreVectorDrain] = {}


def _key(root: Path) -> str:
    return str(root.resolve())


def preparation_policy(root: Path) -> str:
    """Identity of the effective peak envelope; no model load or source read."""
    from . import embedding_index, embeddings, recall_space, semantic_index, semantic_segments

    values = (
        "service-semantic-preparation", embedding_index.PARKED_ATTEMPTS, runtime_resources.SEMANTIC_PREPARATION_BYTES,
        runtime_resources.SEMANTIC_SMALL_RESERVE_BYTES, runtime_resources.SEMANTIC_SOURCE_MAX_BYTES,
        semantic_index.PARSER_VERSION, recall_space.configured_recall_model(),
        recall_space.current_dim(), embeddings.get_embedding_index(root).identity,
        semantic_index.current_registry_identity(root), semantic_segments.semantic_segments_enabled(),
    )
    return hashlib.sha256(repr(values).encode()).hexdigest()


def _input_signature(path: Path) -> str:
    from . import freshness

    try:
        return repr(freshness.stat_signature(path))
    except OSError:
        return "unavailable"


def _small_parent(root: Path, path: Path) -> bool:
    """Use the existing no-encode chunker/parser only on <=1 KiB inputs."""
    from . import embeddings, find_corpus, semantic_index, vault

    try:
        if path.stat().st_size > 1024:
            return False
        with runtime_resources.semantic_preparation(root, path, vectors=True) as prepared:
            page = find_corpus.parse_page(
                path, path.stat().st_mtime, root,
                content=prepared.source.encode("utf-8"),
                resolved_relative=path.relative_to(root).as_posix(),
            )
            if page is None:
                return False
            prepared.check_page(page, vector_dim=0)
            chunks = embeddings._chunks_for_page(root, page, allow_encode=False)
            if chunks is None or len(chunks) > 3:
                return False
            state = semantic_index.current_parent_index_state(root, path, source=prepared.source)
            return len(state.occurrences) <= 3
    except (OSError, UnicodeError, ValueError, vault.PathGuardError,
            runtime_resources.PreparationBudgetExceeded, runtime_resources.PreparationCapacityBusy):
        return False


def publication_ready(root: Path, rel: str, *, expected_hash: str | None = None, claims_required: bool = False) -> bool:
    with _LOCK:
        owner = _ACTIVE.get(_key(root))
    return owner is not None and owner.publication_ready(rel, expected_hash=expected_hash, claims_required=claims_required)


def signal(root: Path, paths: list[str] | tuple[str, ...] = ()) -> None:
    """A hint never creates a worker or execution debt."""
    with _LOCK:
        owner = _ACTIVE.get(_key(root))
        store_owner = _STORE_ACTIVE.get(_key(root))
    if owner is not None:
        owner.signal(paths)
    if store_owner is not None:
        store_owner.wake()


def request_inventory_proof(root: Path, entry, space: str) -> None:
    """Queue only caller-selected witnesses on the existing service dispatcher."""
    with _LOCK:
        owner = _ACTIVE.get(_key(root))
    if owner is not None:
        with owner._lock:
            owner._inventory_proofs[entry.path] = (entry, space)
        owner._wake.set()


def status(root: Path | None) -> dict[str, Any]:
    """Content-free worker state, without allocating a worker, model or sidecar."""
    with _LOCK:
        owner = _ACTIVE.get(_key(root)) if root is not None else None
    if owner is None:
        return {"state": "inactive", "bulk_active": False, "small_active": False}
    with owner._lock:
        return {
            "state": "stopping" if owner._stop.is_set() else "running",
            "bulk_active": owner._bulk_path is not None,
            "small_active": owner._small_active,
        }


def request(root: Path, paths: list[Path], *, edited: bool, claims_required: bool = False) -> int:
    """Durable handoff, then a coalesced hint to the existing recovery owner."""
    rels = []
    for path in paths:
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            continue
        if edited or not publication_ready(root, rel, claims_required=claims_required):
            rels.append(rel)
    receipts = (
        deferred_index.add_receipts(root, rels) if edited
        else deferred_index.ensure_receipts(root, rels)
    )
    if receipts:
        # This only sets bounded hints/Event: it executes no work inline.
        # The owner already polls these durable rows while a terminal is
        # pending, so delaying the hint changes latency, not admission.
        signal(root, tuple(receipt.rel_path for receipt in receipts))
    return len(receipts)


#: Paths per receipt write of the picture-terms pass: an upgrade queues every picture page once.
PICTURE_RECEIPT_BATCH = 512


def enqueue_stale_pictures(root: Path) -> int | None:
    """Queue a re-chunk for each picture page whose chunks were cut before the current picture terms.

    The drain's upsert records the version with the rows, so a second pass after the debt is
    drained finds nothing. Returns how many pages were queued, or None while the catalogue cannot
    list the picture pages yet (the caller asks again on a later turn).
    """
    from . import embeddings, lexstore, picture_terms

    index = embeddings.get_embedding_index(root)
    queued, after = 0, ""
    while True:
        pictures = lexstore.paths_of_file_type(
            root, picture_terms.PICTURE_KIND, after=after, limit=PICTURE_RECEIPT_BATCH
        )
        if pictures is None:
            return None  # the caller asks again; queuing a path twice is idempotent
        if not pictures:
            return queued
        stale = index.stale_picture_terms(pictures, picture_terms.PICTURE_TERMS_VERSION)
        if stale:
            receipts = deferred_index.ensure_receipts(root, stale)
            signal(root, tuple(receipt.rel_path for receipt in receipts))
            queued += len(stale)
        after = pictures[-1]


def start(root: Path) -> SemanticDrain | StoreVectorDrain | None:
    """The service policy's dispatcher, or a store-mode vault's vector catch-up under the workstation policy.

    The workstation policy embeds a file-mode vault's writes inline, so it starts no dispatcher for one. A store-mode
    vault's commits queue no receipt there, and nothing else follows its audit trail into the vector sidecar.
    """
    if os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
        return None
    if mode.service_profile_enabled():
        return SemanticDrain(root).start()
    from .vault_store import vectors

    return StoreVectorDrain(root).start() if vectors.in_store_mode(root) else None


def _store_vector_turn(
    root: Path, stop: threading.Event, recoveries: Iterator[bool], *, pages: int | None = None,
) -> tuple[bool, bool, float]:
    """One bounded store-mode vector turn, for either policy: (progressed, more work waiting, seconds to the next)."""
    from .vault_store import vectors

    try:
        report = vectors.drain(root, stop=stop, pages=vectors.PAGES_PER_TURN if pages is None else pages)
    except foreground_priority.BulkCancelled:
        return False, False, IDLE_POLL_SECONDS
    if report.blocked is not None:
        return False, False, IDLE_POLL_SECONDS  # the backend is off or cannot load: the work waits
    settling = not stop.is_set() and (report.embedded or not report.more) and next(recoveries, False)
    return report.progressed, report.more, MIN_WAKE_SECONDS if report.more or settling else IDLE_POLL_SECONDS


def _recovery_turns(root: Path, stop: threading.Event) -> Iterator[bool]:
    from .governance import receipts
    from .vault_store import governed

    parked: dict[Path, tuple[Any, float, float]] = {}
    changed = 0
    failure: str | None = None
    while not stop.is_set():
        try:
            for more in governed.recovery_turns(root, stop, TURN_LIMIT, parked):
                if not more:
                    changed, failure = 0, None  # a whole sweep finished
                yield more
        except receipts.RecoveryChanged:
            # A concurrent receipt is ordinary traffic. Retry soon, then at the idle poll while receipts keep moving.
            changed += 1
            yield changed <= RECOVERY_CHANGED_RETRIES
        except Exception as error:  # noqa: BLE001 - marker damage must not stall unrelated vector work
            if repr(error) != failure:
                failure = repr(error)
                log.warning("a recovery stays staged for the next turn or owner reconcile", exc_info=True)
            yield False


def _load_average() -> float | None:
    """The one-minute load average, or None where the system reports none (Windows)."""
    try:
        return os.getloadavg()[0]
    except (AttributeError, OSError):
        return None


def _overload_rest(took: float) -> float:
    """The seconds to rest after a turn of `took` seconds: none unless the machine is overloaded."""
    load = _load_average()
    # The load average counts the whole machine, so it is compared with all its processors, not with this process's share.
    if load is None or load <= (os.cpu_count() or 1):
        return 0.0
    return min(OVERLOAD_REST_FACTOR * took, OVERLOAD_REST_MAX_SECONDS)


class StoreVectorDrain:
    """Bring a store-mode vault's vector sidecar level with the store under the workstation policy.

    `SemanticDrain` runs these turns itself under the service policy. Without this worker no store page is ever
    stamped: dense recall withholds every store page, and each dense read compares every page again. It is not the
    publication owner, so `publication_ready`, `request` and the hints keep their workstation behaviour; a commit's
    `signal` only wakes it. A vault that becomes store-mode while the service runs gets its worker at the next start.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._stop = threading.Event()
        self._recoveries = _recovery_turns(self.root, self._stop)
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._failure: str | None = None
        self._resting = False
        self._catching_up = False

    def start(self) -> StoreVectorDrain:
        with _LOCK:
            existing = _STORE_ACTIVE.get(_key(self.root))
            if existing is not None and existing._alive():
                if existing._stop.is_set():
                    raise RuntimeError("store-mode vector drain is still running during shutdown")
                return existing
            self._wake.set()
            self._thread = threading.Thread(target=self._run, name="exomem-store-vectors", daemon=True)
            _STORE_ACTIVE[_key(self.root)] = self
            self._thread.start()
        return self

    def wake(self) -> None:
        self._wake.set()

    def _alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        interval = IDLE_POLL_SECONDS
        while not self._stop.is_set():
            self._wake.wait(timeout=interval)
            self._wake.clear()
            if self._stop.is_set():
                break
            began = time.monotonic()
            progressed, interval = self._turn()
            rest = _overload_rest(time.monotonic() - began) if progressed else 0.0
            if bool(rest) != self._resting and progressed:  # once for each busy time, not for each turn
                self._resting = bool(rest)
                log.info("store-mode vectors %s", "rest between turns: the machine is overloaded" if rest
                         else "no longer rest between turns")
            if rest:
                # Not on `_wake`: a commit must not end the rest. It stays set, so the commit is seen right after.
                self._stop.wait(timeout=rest)
                interval = max(0.0, interval - rest)

    def _turn(self) -> tuple[bool, float]:
        """One bounded drain turn: (progressed, seconds until the next one)."""
        if mode.defer_expensive_indexes():
            return False, IDLE_POLL_SECONDS  # quiet mode defers encoding, as the file watcher defers its embeds
        try:
            progressed, more, interval = _store_vector_turn(self.root, self._stop, self._recoveries)
        except Exception as error:  # noqa: BLE001 - the audit trail keeps the work; the next turn resumes it
            reason = f"{type(error).__name__}: {error}"
            if reason != self._failure:  # a poll every 30 s must not log the same failure each time
                self._failure = reason
                log.warning("store-mode vector turn failed: %s", reason, exc_info=True)
            return False, IDLE_POLL_SECONDS
        self._failure = None
        if progressed:
            process_memory.trim_allocator()
        if more:
            self._catching_up = True
        elif self._catching_up:
            self._catching_up = False
            log.info("store-mode vectors caught up with the store")
        return progressed, interval

    def stop(self, *, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, timeout))
        if self._alive():
            raise RuntimeError("store-mode vector drain is still running during shutdown")
        self._forget()

    def join(self) -> None:
        """Finish already-stopped native work before interpreter teardown."""
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join()
        self._forget()

    def _forget(self) -> None:
        with _LOCK:
            if _STORE_ACTIVE.get(_key(self.root)) is self:
                _STORE_ACTIVE.pop(_key(self.root), None)


class SemanticDrain:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._recoveries = _recovery_turns(self.root, self._stop)
        self._small_active = False
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._bulk_thread: threading.Thread | None = None
        self._bulk_path: str | None = None
        self._hints: set[str] = set()
        #: The hinted pages that found the bulk slot taken, and how many such pages in a row have had it since.
        self._held: set[str] = set()
        self._saves_ahead = 0
        self._scan_after = 0
        self._scan_through: int | None = None
        self._proofs: OrderedDict[str, Any] = OrderedDict()
        self._inventory_proofs: OrderedDict[str, Any] = OrderedDict()
        self._proof_yield_to_mutations = False
        # Picture pages cut before the current picture terms are queued once per worker start (file mode).
        self._pictures_checked = False

    def start(self) -> SemanticDrain:
        with _LOCK:
            existing = _ACTIVE.get(_key(self.root))
            if existing is not None:
                if existing._alive():
                    if existing._stop.is_set():
                        raise RuntimeError("semantic drain is still running during shutdown")
                    return existing
            self._stop.clear()
            self._wake.set()
            self._thread = threading.Thread(target=self._run, name="exomem-semantic-drain", daemon=True)
            _ACTIVE[_key(self.root)] = self
            self._thread.start()
        return self

    def _alive(self) -> bool:
        return any(thread is not None and thread.is_alive() for thread in (self._thread, self._bulk_thread))

    def signal(self, paths=()) -> None:
        with self._lock:
            for path in paths:
                if len(self._hints) >= SCAN_LIMIT:
                    break
                self._hints.add(path)
        self._wake.set()

    def publication_ready(self, rel: str, *, expected_hash: str | None = None, claims_required: bool = False) -> bool:
        with self._lock:
            proof = self._proofs.get(rel)
        if proof is None:
            from . import embeddings

            proof = embeddings.reconstruct_publication(self.root, self.root / rel)
        return (
            proof is not None
            and (expected_hash is None or proof.guard.expected_content_hash == expected_hash)
            and proof.current(self.root, claims_required=claims_required)
        )

    def _inventory_turn(self) -> bool:
        from . import (
            capture_inventory,
            embeddings,
            find_corpus,
            passage_evidence,
            semantic_contract,
        )

        with self._lock:
            if not self._inventory_proofs:
                return False
            path, (entry, space) = self._inventory_proofs.popitem(last=False)
        publication = semantic_contract.borrow_capture_inventory(self.root)
        if publication is None:
            with self._lock:
                self._inventory_proofs.setdefault(path, (entry, space))
            return False  # Existing idle recovery revisits temporarily unpublished inputs.
        inventory = publication[0]
        if inventory.entries.get(path) != entry:
            return True  # Stale queued work has no authority over a newer capture.
        data = capture_inventory.read_canonical(self.root, path)
        if data is None or hashlib.sha256(data).hexdigest() != entry.source_hash:
            return True
        page = find_corpus.parse_page(self.root / path, 0, self.root, content=data, resolved_relative=path)
        chunks = passage_evidence.declared_chunks(page) if page is not None else None
        if chunks is not None:
            embeddings.get_embedding_index(self.root).reconstruct_chunk_receipt(path, [chunk.text for chunk in chunks], space=space)
        return True

    def _run(self) -> None:
        interval = IDLE_POLL_SECONDS
        while not self._stop.is_set():
            self._wake.wait(timeout=interval)
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                progressed, interval = self._turn()
                if progressed:
                    process_memory.trim_allocator()
            except Exception:  # noqa: BLE001 - debt is durable, no source in diagnostics
                log.warning("service semantic recovery turn failed")
                interval = RETRY_POLL_SECONDS

    def _turn(self) -> tuple[bool, float]:
        """Run one bounded turn; return (progressed, seconds until the next one).

        The 1 s cadence is only for debt that can run now. A time-gated retry
        wakes the loop at its ``next_attempt_at``; a parent refused for
        ``resource_budget_exceeded`` waits for changed input or policy and
        sets no cadence, because the writer hints (``signal``/``_wake``) and
        the idle poll deliver that change.
        """
        from .vault_store import vectors

        began_proof = time.monotonic()
        proof_progressed = False if self._proof_yield_to_mutations else self._inventory_turn()
        self._proof_yield_to_mutations = False
        proof_elapsed = time.monotonic() - began_proof
        if proof_progressed and proof_elapsed >= TURN_OVERHEAD_SECONDS:
            # A proof that spends the allowance yields the next turn to mutation debt.
            self._proof_yield_to_mutations = True
            return True, MIN_WAKE_SECONDS
        if vectors.in_store_mode(self.root):
            progressed, interval = self._store_turn(pages=max(1, vectors.PAGES_PER_TURN - int(proof_progressed)))
            return progressed or proof_progressed, MIN_WAKE_SECONDS if proof_progressed else interval
        if not self._pictures_checked:
            try:
                self._pictures_checked = enqueue_stale_pictures(self.root) is not None
            except Exception:  # noqa: BLE001 - the pass runs again next turn and never holds back queued debt
                log.debug("picture re-chunk pass failed; it runs again next turn", exc_info=True)
        with self._lock:
            hints = self._hints
            self._hints = set()
        hinted = deferred_index.snapshot(self.root, paths=hints, limit=SCAN_LIMIT) if hints else []
        if self._scan_through is None:
            self._scan_through = deferred_index.semantic_scan_ceiling(self.root)
        page = deferred_index.snapshot(
            self.root, after_rowid=self._scan_after, through_rowid=self._scan_through, limit=SCAN_LIMIT,
        )
        if not page:
            self._scan_after = 0
            self._scan_through = deferred_index.semantic_scan_ceiling(self.root)
            page = deferred_index.snapshot(
                self.root, after_rowid=0, through_rowid=self._scan_through, limit=SCAN_LIMIT,
            )
        seen: set[str] = set()
        ahead = self._held if self._saves_ahead < SAVES_AHEAD_LIMIT else frozenset()
        held: set[str] = set()
        attempted = int(proof_progressed)
        overhead = proof_elapsed
        progressed = proof_progressed
        runnable_pending = False
        policy = preparation_policy(self.root)
        def candidates():
            # A save that waited while a long page held the bulk slot has it before the sweep takes it again.
            for receipt in hinted:
                with self._lock:
                    if self._bulk_path is not None:
                        break
                if receipt.rel_path in ahead:
                    yield receipt, False
            # Reserve one execution for the finite sweep before hints. The
            # frozen rowid tail prevents arrivals from postponing old debt or
            # revisits of work skipped while the bulk slot was occupied.
            scanned = iter(page)
            for receipt in scanned:
                yield receipt, True
                if attempted:
                    break
            for receipt in hinted:
                yield receipt, False
            for receipt in scanned:
                yield receipt, True

        for receipt, scanned in candidates():
            if self._stop.is_set() or attempted >= TURN_LIMIT or overhead >= TURN_OVERHEAD_SECONDS:
                runnable_pending = True
                break
            if scanned:
                self._scan_after = receipt.scan_rowid
            if receipt.rel_path in seen:
                continue
            seen.add(receipt.rel_path)
            began = time.monotonic()
            path = self.root / receipt.rel_path
            signature = _input_signature(path)
            with self._lock:
                inflight = self._bulk_path == receipt.rel_path
            if inflight:
                if receipt.rel_path in hints:
                    held.add(receipt.rel_path)  # saved again while its earlier bytes are embedded
                overhead += time.monotonic() - began
                continue  # the bulk thread wakes the loop when it finishes
            if not deferred_index.semantic_receipt_eligible(
                receipt, input_signature=signature, policy=policy, now=time.time()
            ):
                overhead += time.monotonic() - began
                continue
            small = _small_parent(self.root, path)
            overhead += time.monotonic() - began
            if small:
                attempted += 1
                with self._lock:
                    self._small_active = True
                try:
                    self._execute(receipt, "foreground", signature, policy)
                finally:
                    with self._lock:
                        self._small_active = False
                progressed = True
            else:
                with self._lock:
                    if self._bulk_path is not None:
                        if receipt.rel_path in hints:
                            held.add(receipt.rel_path)
                        continue  # the bulk thread wakes the loop when it finishes
                    attempted += 1
                    self._saves_ahead = self._saves_ahead + 1 if receipt.rel_path in ahead else 0
                    self._bulk_path = receipt.rel_path
                    thread = threading.Thread(
                        target=self._bulk, args=(receipt, signature, policy),
                        name="exomem-semantic-bulk", daemon=True,
                    )
                    self._bulk_thread = thread
                    thread.start()
                progressed = True
        # Retain hinted paths not visited in this bounded turn. Their rows, not
        # this volatile hint, own execution across crashes and hint overflow. A page that waited for
        # the bulk slot keeps its hint for as long as it has a row.
        gone = self._held - {receipt.rel_path for receipt in hinted}
        self._held = held | (self._held - seen - gone)
        kept = [*sorted(self._held), *sorted(hints - seen - gone - self._held)]
        with self._lock:
            self._hints.update(kept[:max(0, SCAN_LIMIT - len(self._hints))])
        if progressed:
            return True, MIN_WAKE_SECONDS
        if not page or page[-1].scan_rowid >= self._scan_through:
            # The sweep finished: only rows past its frozen tail (arrivals no
            # hint announced) are runnable debt for the next one.
            runnable_pending = runnable_pending or deferred_index.semantic_scan_ceiling(self.root) > self._scan_through
        else:
            runnable_pending = True
        if runnable_pending:
            return False, RETRY_POLL_SECONDS
        now = time.time()
        due = deferred_index.semantic_next_retry_at(self.root, after=now)
        if due is None:
            return False, IDLE_POLL_SECONDS
        return False, min(IDLE_POLL_SECONDS, max(MIN_WAKE_SECONDS, due - now))

    def _store_turn(self, *, pages: int | None = None) -> tuple[bool, float]:
        """A store-mode vault's turn. Its changes are the store's audit rows, not receipts.

        Pages come from the store. Once vectors land, staged recoveries can settle on the store thread.
        """
        progressed, _more, interval = _store_vector_turn(self.root, self._stop, self._recoveries, pages=pages)
        return progressed, interval

    def _bulk(self, receipt, signature: str, policy: str) -> None:
        try:
            self._execute(receipt, "bulk", signature, policy)
        finally:
            with self._lock:
                self._bulk_path = None
            process_memory.trim_allocator()
            self._wake.set()

    def _execute(self, receipt, work_class: str, signature: str, policy: str) -> None:
        from . import derived_drain, embeddings

        with self._lock:
            self._proofs.pop(receipt.rel_path, None)
        try:
            with (
                foreground_priority.cancellable(self._stop),
                runtime_resources.model_work(work_class, cancel_event=self._stop),
            ):
                result = embeddings.upsert_after_write_status(
                    self.root, [self.root / receipt.rel_path], defer_during_warm=False,
                )
            if self._stop.is_set():
                return
            proof = result.publication
            if result.status == "completed" and proof is not None and proof.current(self.root):
                # Stale preparation can neither retire a later revision nor
                # register its proof as the completion of that later edit.
                if deferred_index.clear_receipts(self.root, [receipt]) == 1:
                    with self._lock:
                        self._proofs[receipt.rel_path] = proof
                        while len(self._proofs) > PROOF_LIMIT:
                            self._proofs.popitem(last=False)
                    derived_drain.signal(self.root)
                return
            code = {
                "embedding_preparation_budget_exceeded": "resource_budget_exceeded",
                "embedding_preparation_busy": "preparation_busy",
                "embedding_input_unavailable": "input_unavailable",
                "embedding_input_drifted": "input_changed",
            }.get(result.code, "embedding_failed")
        except foreground_priority.BulkCancelled:
            return
        except Exception:  # noqa: BLE001 - stable code, durable exact receipt
            code = "embedding_failed"
        if not self._stop.is_set():
            deferred_index.retry_semantic(
                self.root, receipt, failure_code=code, input_signature=signature, policy=policy,
            )

    def stop(self, *, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        deadline = time.monotonic() + max(0.0, timeout)
        for thread in (self._thread, self._bulk_thread):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if self._alive():
            raise RuntimeError("semantic drain is still running during shutdown")
        self._forget()

    def join(self) -> None:
        """Finish already-stopped native work before interpreter teardown."""
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join()
        # The dispatcher can assign a bulk worker until the dispatcher exits.
        thread = self._bulk_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join()
        if self._alive():
            raise RuntimeError("semantic drain is still running during shutdown")
        self._forget()

    def _forget(self) -> None:
        with _LOCK:
            if _ACTIVE.get(_key(self.root)) is self:
                _ACTIVE.pop(_key(self.root), None)
