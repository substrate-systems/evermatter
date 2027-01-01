"""Bounded exact relation discovery over an already-current graph view."""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import (
    epistemic_graph,
    find,
    freshness,
    memory_refs,
    read_door,
    readiness,
    relation_registry,
    request_budget,
)
from .governance import egress
from .published_admission import admission_of

log = logging.getLogger(__name__)

MAX_COUNTERPARTS = 4
#: Guards against a runaway only: a lookup past one of them ends the same way each time, so its lines stay unchecked.
REPLACEMENT_EDGE_LIMIT = 4096
REPLACEMENT_SOURCE_LIMIT = 1024
#: A lookup's first time limit. One that runs out of it gets twice the time at the next recall, up to
#: `REPLACEMENT_LONGEST` times this limit, so a lookup that needs longer ends instead of failing each time.
REPLACEMENT_SECONDS = 0.1
REPLACEMENT_LONGEST = 32
#: For each vault whose lookup ran out of time: how many times the first limit the next one gets, and how many lines
#: the one that ran out asked about.
_LONGER: dict[Path, tuple[int, int]] = {}


def reader_view(root: Path, purpose: str | None = None) -> Callable[[str], bool] | None:
    return egress.reader_view(root, purpose=purpose)


def _store_checkpoint(root: Path) -> freshness.RecallFreshnessCheckpoint | None:
    """The store checkpoint at this request's snapshot, or None when the vault is in file mode.

    The snapshot is the checkpoint: the graph rows that the lend reads are current at the same
    revision, so nothing is re-proven after the read.
    """
    from .collection_store import connection
    from .vault_store import mode
    from .vault_store import read as store_read

    if not mode.store_mode_for_reads(root):
        return None
    try:
        return store_read.recall_checkpoint(root, "vault")
    except connection.CollectionStoreError as error:
        if error.code != store_read.NOT_ACTIVE:
            raise
        return None  # the records stopped saying store mode: the file-mode path decides


@egress.proven_withheld_scope(reuse=True)
def discover(
    root: Path,
    unit_refs: Sequence[str],
    *,
    accept: Callable[[dict[str, Any]], bool] | None = None,
    keep: Callable[[str], bool] | None = None,
    deadline: float | None = None,
    outgoing_sources: Mapping[str, Sequence[tuple[str, Sequence[Mapping[str, Any]]]]] | None = None,
    accept_outgoing: Callable[[dict[str, Any]], bool] | None = None,
    replacement_nodes: Mapping[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Discover references once; the caller admits exact units before the cap.

    Managed enrichment uses the live graph. A one-shot command can prove an
    inherited graph before its bounded lookup. If publication moves during
    hydration, discard every tentative reference.
    """
    def result(status: str, units=(), outgoing=()) -> dict[str, Any]:
        return {"status": status, "units": list(units),
                **({"outgoing": list(outgoing)} if accept_outgoing is not None else {})}

    references = tuple(dict.fromkeys(
        ref for ref in unit_refs
        if "#" in ref and memory_refs.parse_memory_ref(ref.partition("#")[0]) is not None
    ))
    if not references and not replacement_nodes:
        return result("available")
    budget = request_budget.current()
    if deadline is None:
        deadline = budget.deadline if budget else time.monotonic() + request_budget.ACTIVATION_DOOR_BUDGET_SECONDS
    elif budget is not None:
        deadline = min(deadline, budget.deadline)
    allowed = deadline - time.monotonic()

    def check_deadline() -> None:
        if time.monotonic() >= deadline:
            raise TimeoutError

    conn = None
    try:
        check_deadline()
        index = epistemic_graph.EpistemicGraphIndex(root)
        publication = None
        authority = None
        stored = None
        standalone_state = None
        current_reader = keep.fresh(withheld=frozenset()) if isinstance(keep, egress.ReaderView) else None
        if current_reader is not None and (admission := admission_of(current_reader)) is not None:
            authority = admission.identity()
            if authority is not None:
                retained = index._open_published_read(current_reader, deadline=deadline)
                check_deadline()
                if retained is not None:
                    conn, publication = retained
        if publication is not None:
            resolver = publication.resolver
            # Admission pinned deleted sources; a predicate created earlier captured the old set.
            current_reader = current_reader.fresh()
            current_admission = admission_of(current_reader)
            if current_reader is None or current_admission is None or current_admission.identity() != authority:
                return result("unavailable")
        else:
            stored = _store_checkpoint(root)
            checkpoint = (
                stored if stored is not None else freshness.live_recall_checkpoint(root, "vault")
            )
            if replacement_nodes is None:
                if checkpoint is None:
                    return result("unavailable")
                resolver = find.recall_resolver_snapshot_at_checkpoint(root, checkpoint)
                if resolver is None:
                    return result("unavailable")
                conn = index._open_read_snapshot(live_only=True)
            else:
                # The unrestricted lookup starts with exact graph keys and never resolves a page name.
                resolver = None
                if checkpoint is not None:
                    conn = index._open_read_snapshot(live_only=True, check=check_deadline)
                if conn is None and stored is None and budget is None and not readiness.runtime_managed():
                    # A one-shot reader uses the ordinary proof of an inherited graph generation.
                    standalone_state = index._standalone_snapshot_state(deadline=deadline)
                    if standalone_state is None:
                        return result("unavailable")
                    conn = index._open_read_snapshot(prove=epistemic_graph.SINGLE_FLIGHT)
                    if conn is not None:
                        deadline = time.monotonic() + allowed
            if conn is None:
                return result("unavailable")
            instance = conn.execute("SELECT value FROM main.graph_meta WHERE key = 'instance'").fetchone()
            snapshot_instance = instance[0] if instance is not None else None
        # The shared SQL row cap bounds volume; the progress handler bounds work.
        conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        check_deadline()
        # Decision read: the references decide whether a correction or an edit may drop a unit, so the view
        # refuses during a parser pass.
        view = epistemic_graph.GraphView(
            root, conn, keep=current_reader if publication is not None else keep, resolver=resolver,
            check=check_deadline if replacement_nodes is not None else None, exact=True,
        )

        def still_current() -> bool:
            check_deadline()
            if standalone_state is not None:
                current = index._standalone_snapshot_is_current(
                    view.conn, standalone_state, deadline=deadline,
                )
            elif publication is not None:
                final_reader = keep.fresh(withheld=frozenset())
                final_admission = admission_of(final_reader)
                current = (
                    final_reader is not None and final_admission is not None
                    and final_admission.identity() == authority
                    and index._published_read_is_current(publication, final_reader, deadline=deadline, conn=conn)
                )
            else:
                current = stored is not None or (
                    not freshness.external_pending(root)
                    and freshness.recall_checkpoint_is_current(root, "vault", checkpoint)
                    and index._snapshot_instance_is_current(snapshot_instance, deadline=deadline)
                )
            check_deadline()
            return current

        if replacement_nodes is not None:
            # The canonical store can acknowledge text before it publishes that text's graph rows.
            if stored is not None and conn.execute("SELECT 1 FROM store_derivation_queue LIMIT 1").fetchone():
                return result("unavailable")
            replaced = view.replaced_units(
                replacement_nodes, edge_limit=REPLACEMENT_EDGE_LIMIT, source_limit=REPLACEMENT_SOURCE_LIMIT,
            )
            if not still_current():
                return result("unavailable")
            if replaced is None:
                return result("partial")
            return {**result("available"), "replaced": replaced}

        seeds: dict[str, str] = {}
        outgoing_seeds: dict[str, tuple[str, str, frozenset[str]]] = {}
        partial = False
        for reference in references:
            check_deadline()
            candidates = view.indexed_units(reference)
            if len(candidates) != 1:
                partial = True
                continue
            seeds[candidates[0]["node_key"]] = reference
            versions = (outgoing_sources or {}).get(reference)
            if versions and accept_outgoing is not None:
                parent = view.parent(candidates[0]["path"])
                resolved = parent.structure.resolve_unit(reference) if parent is not None else None
                unit = (parent.structure.units[resolved.index]
                        if resolved is not None and resolved.status == "found" and resolved.index is not None
                        else None)
                relations = next((relations for source_hash, relations in versions
                                  if unit is not None and source_hash and unit.source_hash == source_hash), None)
                if relations is None:
                    partial = True
                    continue
                outgoing_seeds[candidates[0]["node_key"]] = (
                    reference, unit.source_hash, frozenset(str(row.get("raw") or "") for row in relations),
                )
        admitted: dict[str, dict[str, Any]] = {}
        per_seed: dict[str, int] = {}
        outgoing: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        outgoing_counts: dict[str, int] = {}

        def counterpart(node_key: str) -> dict[str, Any] | None:
            node = view.node(node_key)
            reference = ((node or {}).get("metadata") or {}).get("unit_ref")
            if not reference:
                return None
            candidates = view.indexed_units(reference)
            if len(candidates) != 1 or candidates[0]["node_key"] != node["node_key"]:
                return None
            parent = view.parent(node["path"])
            resolved = parent.structure.resolve_unit(reference) if parent is not None else None
            if resolved is None or resolved.status != "found" or resolved.index is None:
                return None
            return {"unit_ref": reference, "path": node["path"],
                    "fingerprint": parent.structure.units[resolved.index].fingerprint}

        def inspect_outgoing(edge: dict[str, Any]) -> None:
            nonlocal partial
            check_deadline()
            source = outgoing_seeds.get(edge.get("src_key"))
            if (source is None or accept_outgoing is None
                    or not relation_registry.traversable_resolution_status(edge.get("registry_status"))):
                return
            source_ref, source_hash, authored = source
            metadata = edge.get("metadata") or {}
            if edge.get("origin") != "semantic_relation" or (
                not metadata.get("stored_relationship") and metadata.get("raw") not in authored
            ):
                return
            candidate = counterpart(str(edge.get("dst_key") or ""))
            if candidate is None:
                # The graph resolves names against visible candidates, so its
                # closed ambiguous outcome is incomplete for every reader.
                # Other unresolved targets stay silent for restricted readers:
                # withholding a page must look like its absence.
                if metadata.get("fragment_resolution") not in {None, "unit"} and (
                    keep is None or metadata.get("target_resolution") != "unresolved"
                    or metadata.get("fragment_resolution") == "ambiguous"
                ):
                    partial = True
                return
            reference = candidate["unit_ref"]
            if reference == source_ref:
                return
            key = (source_ref, source_hash, edge["relation_type"], reference)
            if key in outgoing:
                return
            candidate.update(source_ref=source_ref, source_hash=source_hash,
                             relation=edge["relation_type"])
            if not accept_outgoing(candidate):
                return
            check_deadline()
            if outgoing_counts.get(source_ref, 0) >= MAX_COUNTERPARTS:
                partial = True
                return
            outgoing[key] = candidate
            outgoing_counts[source_ref] = outgoing_counts.get(source_ref, 0) + 1

        def inspect(edge: dict[str, Any]) -> bool:
            inspect_outgoing(edge)
            # Outgoing pointers spend no incoming correction slot. Both share this
            # existing row scan and deadline; optional pointers never widen either.
            return incoming(edge)

        def incoming(edge: dict[str, Any]) -> bool:
            nonlocal partial
            check_deadline()
            target = seeds.get(edge.get("dst_key"))
            if (target is None
                    or not relation_registry.traversable_resolution_status(edge.get("registry_status"))
                    or not view.has(edge, "corrects")):
                return False
            candidate = counterpart(str(edge.get("src_key") or ""))
            if candidate is None:
                return False
            reference = candidate["unit_ref"]
            if reference == target or reference in admitted:
                return False
            candidate.update(
                corrects=target, relation=edge["relation_type"],
                family=(edge.get("metadata") or {}).get("relation_family"),
            )
            if accept is None or not accept(candidate):
                return False
            check_deadline()
            if per_seed.get(target, 0) >= MAX_COUNTERPARTS:
                partial = True
                return False
            admitted[reference] = candidate
            per_seed[target] = per_seed.get(target, 0) + 1
            return True

        _edges, overflow = view.neighbor_edges(
            set(seeds), limit=MAX_COUNTERPARTS * len(references), accept=inspect,
        )
        if not still_current():
            return result("unavailable")
        return result("partial" if partial or overflow or view.unavailable else "available",
                      admitted.values(), outgoing.values())
    except TimeoutError:
        return result("budget_exhausted")
    except sqlite3.Error:
        return result("budget_exhausted" if time.monotonic() >= deadline else "unavailable")
    finally:
        if conn is not None:
            try:
                conn.set_progress_handler(None, 0)
            except sqlite3.Error:
                # Publication may already have cycled this tracked reader.
                pass
            conn.close()


def replaced_units(
    root: Path, predecessors: Mapping[str, tuple[str, str]], *, seconds: float | None = None,
) -> frozenset[str] | None:
    """The exact replaced keys, or None when the current graph cannot prove coverage in time.

    `seconds` is the least time that the lookup gets. A lookup that ran out of time leaves the next one of its vault
    more, until one that asks about as many lines ends within the first limit again. A one-shot reader has no next
    lookup, so it gets the longest time at once.
    """
    if not predecessors:
        return frozenset()
    vault, began = Path(root), time.monotonic()
    times, lines = _LONGER.get(vault, (1, 0)) if readiness.runtime_managed() else (REPLACEMENT_LONGEST, 0)
    found = discover(root, (), replacement_nodes=predecessors,
                     deadline=began + max(REPLACEMENT_SECONDS * times, seconds or 0.0))
    if found["status"] == "budget_exhausted":
        _LONGER[vault] = (min(times * 2, REPLACEMENT_LONGEST), max(lines, len(predecessors)))
    elif len(predecessors) >= lines and time.monotonic() - began <= REPLACEMENT_SECONDS:
        _LONGER.pop(vault, None)
    if found.get("replaced") is None:
        # The caller decides whether it serves its lines unchecked or not at all; the status names the cause: time, graph currency or a cut lookup.
        log.warning("replacement coverage unproven: %s", found["status"])
        # The reply then lacks a block that another read of the same store has, so beside the read engine it is no measure.
        # A lookup past its row or source limit (`partial`) ends the same way each time, so its reply stays a measure.
        if found["status"] != "partial":
            read_door.left_to_record(read_door.CUT_SEARCH)
    return found.get("replaced")
