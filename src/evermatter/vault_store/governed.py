"""Governance around a store-mode lifecycle commit (OpenSpec make-vault-store-canonical D2, D7).

A governed page's trash and recovery keep file mode's protocol, and the store commit takes the
place of the held rename. Before the commit, ``lifecycle`` writes the receipt intent and the
tombstone (or the staged recovery marker) under the governance folder, which the store does not
own. After it, the writer drops the vectors of the trashed paths, and ``lifecycle`` settles the
tombstone and the receipt from what the store and the vector and CLIP sidecars hold. An item that
no policy governs takes none of this.

The crash windows are file mode's, with the commit where the rename was:

- A kill before the commit leaves a pending tombstone or a staged marker whose items are still at
  their source. Reconcile aborts the receipt and removes the marker.
- A kill after the commit leaves one whose items are placed. Reconcile commits the receipt once no
  derived row of a trashed path is left, or once a restored page's derivatives are exact.
- A kill between the commit and the vector purge leaves vector rows of a trashed path. The vector
  stamp rule withholds them from readers, and the drain purges them.
- A kill after some binaries of a folder were renamed (``binaries`` names that window) splits the
  folder between its source and the trash. Neither side matches the manifest, so reconcile leaves
  the tombstone pending, and it withholds both sides until an operator resolves the split.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from itertools import islice
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def begin_deletion(
    root: Path, *, source_rel: str, trash_rel: str, error_class: Callable[..., Exception]
) -> Any:
    """The governed deletion of ``source_rel``, or None when nothing that it trashes is governed.

    Run it after every refusal of the writer and before its commit: it writes the receipt intent
    and the pending tombstone. A refusal raises ``error_class`` with the lifecycle's code.
    """
    from ..governance import lifecycle

    try:
        return lifecycle.begin_store_deletion(root, source_rel=source_rel, trash_rel=trash_rel)
    except lifecycle.LifecycleError as error:
        raise error_class(code=error.code, reason=error.reason, details=error.details) from error


def begin_recovery(
    root: Path, *, trash_rel: str, restore_rel: str, error_class: Callable[..., Exception]
) -> Any:
    """The governed recovery of ``trash_rel``, or None when nothing that it restores is governed."""
    from ..governance import lifecycle

    try:
        return lifecycle.begin_store_recovery(root, trash_rel=trash_rel, source_rel=restore_rel)
    except lifecycle.LifecycleError as error:
        raise error_class(code=error.code, reason=error.reason, details=error.details) from error


@contextmanager
def committing(operation: Any) -> Iterator[None]:
    """Around the store commit: a refusal aborts the governed transition, and the commit marks it
    placed.

    The abort settles the receipt only while every item is still at its source, so a commit that
    refused, which moves nothing, aborts, and a write that raised after its commit and its renames
    stays pending for reconcile. So does a commit whose outcome nobody can tell: its items stay
    withheld until reconcile reads which it was. A governed transition's request derives its rows before it settles
    and acknowledges (``derivation.own_rows``), so its reply reports the rows that settled it.
    """
    from ..governance import lifecycle
    from ..writer_lease import CommitUnconfirmed
    from . import derivation

    try:
        with derivation.own_rows() if operation is not None else nullcontext():
            yield
    except CommitUnconfirmed:
        raise
    except BaseException:
        if operation is not None:
            if operation.operation == "recovery":
                lifecycle.abort_recovery(operation)
            else:
                lifecycle.abort_deletion(operation)
        raise
    if operation is not None:
        lifecycle.placed_in_store(operation)


def settle(root: Path, operation: Any, kind: str, paths: list[str], warnings: list[str]) -> dict:
    """The writer's index report of ``paths`` after the governed transition's commit and its own
    cleanup of what lives outside the store.

    A deletion first drops the vectors of every trashed path, which the drain would drop later, and
    the report says how that went. The settling commits the receipt only when no derived row of a
    trashed path is left, or when every restored page's derivatives are exact; otherwise the content
    stays tombstoned and the writer warns, as file mode does.

    The commit queued the transition's rows, and its request derives them after it releases the
    boundary (``derivation``), ahead of any older backlog and within one slice. So in a request the
    settling runs after that derivation, in a hold of its own (``_settle_after_release``), and the
    acknowledgement carries its report and warning. A transition whose own rows take more than a
    slice settles not exact, as does one whose derivation fails, and reconcile settles it. A caller
    with no request settles here, from the rows as they stand.
    """
    from .. import index_sync, writer_lease
    from . import batch

    report = batch.row_report(kind, paths, root=root)
    if operation is None:
        return report.as_dict()
    purged = None if operation.operation == "recovery" else _purge_vectors(root, operation)

    def with_purge(rows: Any) -> Any:
        return rows if purged is None else index_sync.with_component(rows, purged)

    if writer_lease.defer_until_terminal_persisted(
        lambda: _settle_after_release(root, operation, kind, paths, with_purge)
    ):
        return with_purge(report).as_dict()
    return _finish(operation, with_purge(report), warnings)


def _settle_after_release(
    root: Path, operation: Any, kind: str, paths: list[str], with_purge: Callable[[Any], Any]
) -> list[object]:
    """Settle the transition once its request has derived its rows, in a boundary hold that reads
    their state and records the receipt; the derivation itself never runs under the boundary.

    This runs on the store thread, after the request's own derivation (``derivation.own_rows``): a
    second derivation here would add nothing, and a wait for the thread to derive would stall the
    thread that it waits for. Its report, and the not-exact warning when it leaves the content
    tombstoned, go to the acknowledgement. A settling that fails leaves the content tombstoned for
    reconcile, and the acknowledgement says that too.
    """
    from .. import writer_lease
    from . import batch

    try:
        with writer_lease.active_manager().mutation_guard(root, operation="governed_settle"):
            return _settled(operation, with_purge(batch.row_report(kind, paths, root=root)))
    except Exception:  # noqa: BLE001 - the commit is durable; reconcile settles the receipt
        from ..mutation_terminal import LeafWarning

        log.warning("a governed transition could not settle after its commit", exc_info=True)
        return [LeafWarning(_not_exact(operation))]


def _settled(operation: Any, report: Any) -> list[object]:
    """The settled transition as its acknowledgement takes it: its report, and its warning if any."""
    from ..mutation_terminal import LeafWarning

    warnings: list[str] = []
    _finish(operation, report, warnings)
    return [report, *(LeafWarning(warning) for warning in warnings)]


def _finish(operation: Any, report: Any, warnings: list[str]) -> dict:
    """Commit the transition's receipt when ``report`` proves its derived state exact, else warn."""
    from ..governance import lifecycle

    index = report.as_dict()
    finish = (
        lifecycle.finish_recovery
        if operation.operation == "recovery"
        else lifecycle.finish_deletion
    )
    if not finish(operation, index_report=index):
        warnings.append(_not_exact(operation))
    return index


def _page(source_root: Any, trash_root: Any, manifest: Any) -> str | None:
    """A single page has bounded revalidation under the writer. Folders still need reconcile.

    A folder holding one page also has a one-item manifest. Only an operation whose roots are that item's own
    paths moved a page alone.
    """
    if not isinstance(manifest, (list, tuple)) or len(manifest) != 1:
        return None
    item = manifest[0]
    field = item.get if isinstance(item, dict) else lambda name: getattr(item, name, None)
    rel = field("source_path")
    if source_root != rel or trash_root != field("trash_path"):
        return None
    return rel if isinstance(rel, str) and rel.lower().endswith(".md") else None


#: A staged recovery that its proof leaves to reconcile, or that is not exact yet, waits this long before
#: its next proof, doubling to the cap, unless its marker or guard changes first. A proof reads the whole
#: receipt history, so retrying such a page at every sweep costs work that grows with that history.
PARK_FIRST_SECONDS = 30.0
PARK_MAX_SECONDS = 1800.0


def recovery_turns(
    root: Path, stop: threading.Event, limit: int,
    parked: dict[Path, tuple[Any, float, float]] | None = None,
) -> Iterator[bool]:
    """Take a bounded slice after embedding or at idle. Yield whether the sweep has more work.

    Both drain policies keep their own cursor. Scan a staged marker once per sweep, including
    after a restart. Validate receipts outside the writer and settle ready pages in bounded groups.
    ``parked`` is the caller's, so a page's backoff survives this generator's restart.
    """
    from .. import embeddings
    from ..governance import lifecycle, receipts
    from . import batch, projector, vectors

    parked = {} if parked is None else parked
    signatures: dict[Path, Any] = {}

    def park(path: Path) -> None:
        signature = signatures.get(path)
        held = parked.get(path)
        delay = (min(held[2] * 2, PARK_MAX_SECONDS)
                 if held is not None and held[0] == signature else PARK_FIRST_SECONDS)
        parked[path] = (signature, time.monotonic() + delay, delay)

    def settle(group: list[lifecycle.PendingRecovery], proof: receipts.RecoveryEvidence) -> int:
        completed = 0

        def finish(_writer: Any) -> None:
            nonlocal completed
            deadline = time.monotonic() + projector.HOLD_BUDGET_SECONDS
            # One batched stamp read per hold. Never carry the scan's result across writer admission.
            current = vectors.current_page_hashes(
                root, embeddings.get_embedding_index(root), {p.operation.manifest[0].source_path for p in group},
            )
            # Settling one page derives nothing for another, so one queue read covers the hold.
            reports = batch.row_reports("upsert", [p.operation.manifest[0].source_path for p in group], root=root)
            with proof.hold(deadline):
                for pending in group:
                    if stop.is_set() or time.monotonic() >= deadline:
                        break
                    if pending.unchanged():
                        operation = pending.operation
                        item = operation.manifest[0]
                        if current.get(item.source_path) == item.content_hash:
                            report = reports[item.source_path]
                            if lifecycle.finish_recovery(operation, index_report=report.as_dict(), evidence=proof):
                                parked.pop(pending.operation.marker_path, None)
                            else:
                                park(pending.operation.marker_path)
                    completed += 1

        projector.store_thread_runner(root, operation="governed_settle")(finish)
        return completed

    while not stop.is_set():
        markers = lifecycle.recovery_candidates(root)
        ready = []
        seen: set[Path] = set()
        signatures.clear()
        scanned = False
        while not stop.is_set():
            candidates = list(islice(markers, limit))
            seen.update(path for path, _ in candidates)
            pages = [
                (path, marker, rel)
                for path, marker in candidates
                if (rel := _page(marker.get("source_root"), marker.get("trash_root"), marker.get("manifest"))) is not None
            ]
            if pages:
                current = vectors.current_page_hashes(
                    root, embeddings.get_embedding_index(root), {rel for _, _, rel in pages},
                )
                now = time.monotonic()
                for path, marker, rel in pages:
                    if not (receipts._hex(marker.get("event_id")) and receipts._hex(marker.get("guard_id"))
                            and receipts._hex32(marker.get("operation_nonce"))
                            and rel in current and current[rel] == marker["manifest"][0].get("content_hash")):
                        continue
                    # Taken before the proof: a change after it shows as a new signature next sweep.
                    signature = lifecycle.recovery_signature(root, path, marker)
                    held = parked.get(path)
                    if held is not None and held[0] == signature and now < held[1]:
                        continue
                    signatures[path] = signature
                    ready.append((path, marker))
            if len(candidates) < limit:
                scanned = True
                break
            yield True
        if scanned:
            for path in parked.keys() - seen:
                del parked[path]  # its marker is gone: settled, reconciled or aborted
        if ready and not stop.is_set():
            wanted = {key for _, m in ready for key in (
                m["event_id"], m["guard_id"], m["operation_nonce"], m["event_id"] + ":committed",
            )}
            proof = receipts.RecoveryEvidence(root, wanted)
            try:
                # Cheap parts can share a turn. Sleeping after each one delays an already embedded page.
                deadline = time.monotonic() + projector.HOLD_BUDGET_SECONDS
                for _ in proof.prepare():
                    if stop.is_set():
                        return
                    if time.monotonic() >= deadline:
                        yield True
                        deadline = time.monotonic() + projector.HOLD_BUDGET_SECONDS
                pending = _classified(lifecycle.pending_recoveries(root, ready, proof), ready, park)
                group = list(islice(pending, limit))
                while group and not stop.is_set():
                    completed = settle(group, proof)
                    if not completed:
                        break
                    group = group[completed:] or list(islice(pending, limit))
                    yield True
            except (projector.BoundaryBusy, projector.StoreNotServed):
                pass  # Contention, not a failed proof: parking would back a ready page off for up to the park cap.
            except receipts.RecoveryChanged:
                raise  # A concurrent receipt is ordinary traffic: the caller retries soon, with its own bound.
            except Exception:
                # An error that ends the proof parks no page of its own (`_classified` parks only the pages that
                # the proof judged), so each idle poll would build the whole proof again. Park the pages it was for.
                for path, _ in ready:
                    park(path)
                raise
            del proof
        yield False


def _classified(
    pending: Iterator[Any], ready: list[tuple[Path, dict[str, Any]]], park: Callable[[Path], None],
) -> Iterator[Any]:
    """Pass the proven recoveries through. Once the proof has judged every ready page, park the rest."""
    accepted: set[Path] = set()
    for item in pending:
        accepted.add(item.operation.marker_path)
        yield item
    for path, _ in ready:
        if path not in accepted:
            park(path)  # only reconcile can settle it


def _not_exact(operation: Any) -> str:
    """The warning of a transition whose content must stay hidden for now."""
    from ..governance import lifecycle

    if operation.operation != "recovery":
        return lifecycle.TRASH_NOT_EXACT
    if _page(operation.source_root, operation.trash_root, operation.manifest) is None:
        return lifecycle.RECOVERY_NOT_EXACT
    return (
        "Recovery is staged. The content stays hidden until its indexes are ready. "
        "If it stays hidden after indexing, run reconcile."
    )


def _purge_vectors(root: Path, operation: Any) -> Any:
    """Drop the vector rows of a governed deletion's paths: the drain's own purge, run now so that
    the settling does not wait for the drain. At most ``receipts.MAX_OUTCOMES`` items and their
    frames, in one transaction."""
    from .. import embeddings, index_paths, index_sync

    rels = sorted({*(item.source_path for item in operation.manifest), *operation.residue_paths})
    if not index_paths.sidecar_path(root).exists():
        return index_sync.IndexComponentOutcome("embeddings", "not_required", "no_vector_sidecar")
    try:
        embeddings.get_embedding_index(root).purge_paths_if_present(rels)
    except Exception:  # noqa: BLE001 - the commit is durable; the settling sees the rows left
        log.warning("the vector purge of a governed deletion failed", exc_info=True)
        return index_sync.IndexComponentOutcome("embeddings", "failed", "governed_purge")
    return index_sync.IndexComponentOutcome("embeddings", "completed", "governed_purge")
