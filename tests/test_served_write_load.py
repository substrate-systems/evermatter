"""Measure served saves at the vault store load target (keep-saves-off-the-store-thread, D6)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import statistics
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from threading import Event

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import (
    CLAIM,
    PAGES,
    commit_linked,
    host_identity,
    linked_page,
)
from test_vault_store_migration import ALPHA, vault  # noqa: F401
from test_vault_store_read_write import put, stored  # noqa: F401
from test_vault_store_rederive import project
from test_vault_store_served import call, commit, derived, store_thread
from test_vault_store_write_path import store_rows

from exomem import (
    call_spans,
    command_surface,
    metrics,
    relation_registry,
    semantic_writes,
    vocabulary_delivery,
)
from exomem.cli_ops import OpError, public_refusal
from exomem.collection_store import connection, runtime
from exomem.collection_store.writer import CollectionWriter
from exomem.governance import egress
from exomem.latency_watch import nearest_rank
from exomem.mutation_terminal import reply_leaf
from exomem.request_latency_contract import load_contract
from exomem.vault_store import projector, read, rederive, write
from exomem.write_intake import ACCEPTED_REFUSALS, UNCERTAIN_REFUSALS

REPORT = os.environ.get("EXOMEM_SERVED_WRITE_DRILL_REPORT")
WHY = "Measure the served write path on generated data."
DISK_EDIT = "Knowledge Base/Notes/.Drill File"
DISK_REFRESH = "Reference/Drill File"
# The two scripted conflicts have precommit guards. Other failures keep the effect in their reply.
CONFLICT_REFUSALS = {
    "same_title": ("DRAFT_DESTINATION_OCCUPIED", "PATH_GUARD_CHANGED"),
    "same_page": ("STALE_EDIT",),
}


@dataclass(frozen=True)
class Save:
    operation: str
    tool: str | None
    arguments: dict
    conflict: str | None = None


def remember(title, finding="The harbour survey counted more lanterns."):
    return {"title": title, "status": "draft", "content": f"## Observations\n\n- [finding] {finding}\n"}


def observation_page(index):
    title = f"Survey finding {index}"
    identity = uuid.uuid5(uuid.NAMESPACE_URL, f"served-write-drill:observation:{index}")
    source = (f"---\ntitle: {title}\ntype: insight\nstatus: active\nexomem_id: {identity}\n---\n\n"
              f"# {title}\n\nThe findings follow [[Lantern Claim]].\n\n"
              "## Observations\n\n- [finding] The initial survey saw a lantern.\n")
    return write.PagePut(f"Knowledge Base/Notes/Insights/{title}.md", source.encode())


def script(cell, saves, pages):
    for index in range(saves):
        page_index = (index // 5) % pages
        path, _ = linked_page(page_index, pages=pages)
        match index % 5:
            case 0:
                yield Save("observe", "observe_memory", {
                    "path": observation_page(index // 5).rel,
                    "category": "finding", "content": f"A survey found a bright lamp in {cell} round {index}.",
                })
            case 1:
                yield Save("remember", "remember", remember(f"Lantern survey {cell} {index}"))
            case 2:
                snippet = f"The lantern number {page_index} burns"
                yield Save("edit", "edit_memory", {
                    "path": path, "why": WHY,
                    "operation": {"kind": "replace_string", "old_string": snippet, "new_string": f"{snippet} brightly"},
                })
            case 3:
                yield Save("refresh", None, {"path": f"{DISK_REFRESH} {cell} {index}.md"})
            case 4:
                yield Save("file_owned_edit", "edit_memory", {
                    "path": f"{DISK_EDIT} {cell} {index}.md", "why": WHY,
                    "operation": {"kind": "replace_string", "old_string": "The lamp burns", "new_string": "The lamp burns steadily"},
                })


def conflict_pairs(root):
    # Two distinct drafts reserve the same destination before either caller commits.
    notes = []
    for bird in ("terns", "herons"):
        arguments = remember("Harbour census conflict", f"The harbour census counted fewer {bird}.")
        draft = call(root, "remember", **arguments, validate_only=True, response_detail="full")
        notes.append(Save("remember", "remember", {
            **arguments, **{key: draft[key] for key in ("draft_id", "draft_hash", "draft_token")},
            "relation_disposition": "reviewed_none", "relation_review_hash": draft["draft_hash"],
            "relation_review_reason": "The census is a standalone observation.",
        }, conflict="same_title"))
    contents = read.owned_bytes(root, ALPHA)
    expected_hash = hashlib.sha256(contents).hexdigest()
    edits = [Save("edit", "edit_memory", {
        "path": ALPHA, "why": WHY,
        "operation": {"kind": "replace_string", "old_string": "logs the tide", "new_string": f"reads the {record}",
                      "expected_hash": expected_hash},
    }, conflict="same_page") for record in ("ledger", "table")]
    return notes, edits


def instrument_save_phases(monkeypatch, root):
    # Keep whole phases separate from their nested product spans, and record where they ran.
    def measured(phase, work):
        @wraps(work)
        def run(*args, **kwargs):
            if call_spans.MCP_CALL_TOKEN.get() is None:
                return work(*args, **kwargs)
            thread = "store_thread" if runtime.on_store_thread(root) else "outside_store_thread"
            with call_spans.span(f"{thread}.{phase}"):
                return work(*args, **kwargs)

        return run

    for module, name, phase in (
        (semantic_writes, "preflight_creation", "preflight"),
        (semantic_writes, "preflight_existing", "preflight"),
        (write, "commit", "store_commit"),
        (egress, "postfilter", "terminal_filter"),
        (egress, "postfilter_error", "terminal_filter"),
        (egress, "emit_boundary_receipt", "disclosure_receipt"),
        (vocabulary_delivery, "after_commit", "vocabulary_advice"),
    ):
        monkeypatch.setattr(module, name, measured(phase, getattr(module, name)))


def save(root, case, index, scheduled, dispatched, client):
    started, cpu_started = time.perf_counter(), time.thread_time()
    request_id = str(uuid.uuid4())
    with command_surface.mcp_request_context(request_id, tool=case.tool, arguments=case.arguments) as token:
        try:
            if case.tool is None:
                # The importer commits a refresh after a file's new bytes are already on disk.
                path = case.arguments["path"]
                (root / path).write_text(f"# Survey ledger\n\nReading {index}.\n", encoding="utf-8")
                commit(root, refresh=(path,))
                result = {"committed": True}
            else:
                result = call(root, case.tool, **case.arguments, response_detail="full",
                              implicit_idempotency_scope=request_id, mutation_request_id=request_id)
            error = result.get("error") or {}
            code = error.get("code") or result.get("error_code")
        except projector.BoundaryBusy:
            if case.tool is not None:
                raise
            code, result = "COLLECTION_STORE_BUSY", {"committed": False}
        except Exception as exc:
            result = public_refusal(exc)
            if result is None:
                raise
            code = result["code"]
        finally:
            replied, worker_cpu_ms = time.perf_counter(), (time.thread_time() - cpu_started) * 1000
            call_spans.record_span_since("command.write_after_leaf", "command.write_leaf_returned")
            spans = {span["name"]: span for span in call_spans.pop_call_spans(token)}

    outcome = result.get("outcome")
    committed = result.get("committed")
    if committed is None and isinstance(outcome, Mapping):
        committed = outcome.get("committed")
    diagnostics = result.get("diagnostics", {})
    operational = diagnostics.get("operational", {})
    if committed is None:
        committed = operational.get("committed")
    state = result.get("state") or operational.get("state")
    status = result.get("status") or (result.get("error") or {}).get("status")
    if committed is None and state == "committed":
        committed = True
    if committed is None and code in CONFLICT_REFUSALS.get(case.conflict, ()):
        committed = False
    if committed is None and code is None:
        # A governed write may return a legacy leaf, or put it in the full reply's diagnostics.
        leaf = reply_leaf(diagnostics) if diagnostics else result
        if case.tool == "observe_memory" and type(leaf.get("mutated")) is bool:
            committed = leaf["mutated"]
        elif case.tool == "edit_memory" and leaf.get("path") and not leaf.get("validate_only"):
            committed = True
        elif case.tool == "remember" and leaf.get("path") and leaf.get("ref") and "draft_id" not in leaf:
            committed = True
    return {
        "index": index, "operation": case.operation, "tool": case.tool, "client": client,
        "conflict": case.conflict, "code": code, "committed": committed,
        "terminal_outcome_known": type(committed) is bool or (
            code is not None and code not in UNCERTAIN_REFUSALS and status != "uncertain"
        ),
        "request_id": request_id, "scheduled": scheduled, "dispatched": dispatched, "started": started, "replied": replied,
        "ack_ms": (replied - started) * 1000, "worker_cpu_ms": worker_cpu_ms,
        "call_spans": spans,
        "store_queue_wait_ms": spans.get("store.queue_wait", {}).get("ms"),
        "worker_after_leaf_ms": spans.get("command.write_after_leaf", {}).get("ms"),
        "records_routing_calls": spans.get("post_commit.records_routing", {}).get("count"),
    }


def change_overlay(root, cell, stop):
    began = time.perf_counter()
    path = relation_registry.extension_registry_path(root).relative_to(root).as_posix()
    body = ("schema_version: 1\nextensions:\n  drill.signal:\n    parent: relates_to\n"
            f"    description: Harbour survey for the {cell} cell.\n").encode()
    commit(root, puts=(write.PagePut(path, body),))
    committed = time.perf_counter()
    while True:
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            if rederive.read(reader).state == rederive.CURRENT:
                return began, committed, time.perf_counter()
        if stop.wait(0.5):
            return began, committed, None


class Occupancy(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.observed = []

    def emit(self, record):
        if getattr(record, "event", None) == "store_thread_occupancy":
            self.observed.append((time.perf_counter(), record.fields))


def measurement_point():
    return time.perf_counter(), time.process_time(), time.time(), metrics.snapshot()


def fenced_measurement_point(server, fence_id):
    # A queue take runs after the preceding request or tick logged its full occupancy.
    with command_surface.mcp_request_correlation(fence_id):
        return server.call(measurement_point, read_only=True, wake_maintenance=False)


def end_measurement_point(root, server, fence_id):
    end = frames = unavailable = None

    def sample(writer):
        nonlocal end, frames, unavailable
        end = measurement_point()
        copied, pending_frames = writer.handle.checkpoint_frames(passive=True)
        if copied:
            frames = pending_frames
        else:
            unavailable = "checkpoint busy"

    with command_surface.mcp_request_correlation(fence_id):
        try:
            projector.store_thread_runner(root, operation="served_write_drill_checkpoint")(sample)
        except (projector.BoundaryBusy, projector.StoreNotServed, connection.CollectionStoreError,
                OpError, sqlite3.Error) as error:
            unavailable = getattr(error, "code", type(error).__name__)
    return end or fenced_measurement_point(server, fence_id), frames, unavailable


def run_script(root, server, cell, cases, conflicts, *, rate, clients, fence_id):
    stop = Event()
    with ExitStack() as stack:
        overlay_pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        workers = [stack.enter_context(ThreadPoolExecutor(max_workers=1)) for _ in range(clients)]
        first = fenced_measurement_point(server, fence_id)
        rows, futures = [], []
        try:
            for pair in conflicts:
                pair_started = time.perf_counter()
                pair_index = len(rows)
                active = [workers[i].submit(save, root, case, pair_index + i, pair_started, time.perf_counter(), i)
                          for i, case in enumerate(pair)]
                rows.extend(future.result() for future in active)
            start = time.perf_counter()
            for offset, case in enumerate(cases):
                index = len(rows) + offset
                if rate is not None:
                    scheduled = start + offset / rate
                    time.sleep(max(0.0, scheduled - time.perf_counter()))
                else:
                    scheduled = time.perf_counter()
                if offset == len(cases) // 2:
                    overlay = overlay_pool.submit(change_overlay, root, cell, stop)
                client = index % len(workers)
                future = workers[client].submit(save, root, case, index, scheduled, time.perf_counter(), client)
                futures.append(future)
                if rate is None:
                    future.result()
            rows.extend(future.result() for future in futures)
            last, wal_frames, wal_unavailable = end_measurement_point(root, server, fence_id)
        finally:
            stop.set()
    return rows, overlay.result(), first, last, wal_frames, wal_unavailable


def counter_delta(before, after, name):
    # The registry creates counters on first increment. An absent series has no increments.
    def value(snapshot):
        return next((entry["value"] for entry in snapshot["counters"] if entry["name"] == name), 0)

    return value(after) - value(before)


def p95(values):
    known = sorted(value for value in values if value is not None)
    return nearest_rank(known, 95) if known else None


def population(samples, field, *, unknown_eligibility=0):
    return {
        "measured_samples": sum(row[field] is not None for row in samples),
        "known_eligible_samples": len(samples),
        "unknown_eligibility_samples": unknown_eligibility,
    }


def call_span_summary(rows):
    # One row may contain both a whole phase and its children. Each span keeps its own distribution.
    durations = defaultdict(list)
    for row in rows:
        for name, span in row["call_spans"].items():
            durations[name].append(span["ms"])
    return {name: {"measured_saves": len(values), "mean_ms": statistics.mean(values), "p95_ms": p95(values)}
            for name, values in sorted(durations.items())}


def baseline_measurements(cell, summary, populations, contract, *, scripted_saves, vault_at_target,
                          stage=None):
    reference = contract.references["served-write-load"]
    results = {}
    for metric, bar in reference["measurements"].items():
        if bar.get("cell", cell) != cell or bar.get("stage") not in (None, stage):
            continue
        value = summary[metric]
        sample = populations[metric] if metric in populations else population([summary], metric)
        minimum_arm_samples = reference["saves_per_arm_min"]
        limitations = []
        if not vault_at_target:
            limitations.append("vault below target size")
        if scripted_saves < minimum_arm_samples:
            limitations.append("too few scripted saves for the served baseline")
        if sample["unknown_eligibility_samples"]:
            limitations.append("sample eligibility unknown")
        if sample["measured_samples"] < sample["known_eligible_samples"]:
            limitations.append("eligible measurements missing")
        minimum, maximum = bar.get("min"), bar.get("max")
        strict, minimum_metric_samples = False, None
        if linked := bar.get("latency_bar"):
            declared = contract.bar(linked)
            maximum, strict = declared.threshold_ms, declared.comparison == "<"
            minimum_metric_samples = declared.min_samples
            if sample["measured_samples"] < minimum_metric_samples:
                limitations.append("too few measured samples for the latency bar")
        if source := bar.get("max_from_bar"):
            # The limit only: a value measured once per cell has no sample minimum to meet.
            declared = contract.bar(source)
            maximum, strict = declared.threshold_ms, declared.comparison == "<"
        if ceiling := bar.get("max_from"):
            maximum = summary[ceiling]
            if maximum is None:
                limitations.append("bar limit unavailable")
        if "max_service_cv" in bar:
            service_cv = summary["store_service_cv"]
            if service_cv is None:
                limitations.append("service spread unavailable")
            elif service_cv > bar["max_service_cv"]:
                limitations.append("service spread requires recalculating the queue bar")
        if (cell == "contended" and metric != "process_cpu_per_wall_second"
                and summary["designed_interpreter_load"] is not True):
            limitations.append("the designed interpreter load is unverified")
        if value is None:
            verdict = "unavailable"
        elif limitations:
            verdict = "partial"
        elif "max_from_arm" in bar or "equal_to_arm" in bar:
            verdict = "baseline"
        elif minimum is None and maximum is None:
            verdict = "observed"
        elif ((minimum is not None and value < minimum)
              or (maximum is not None and (value > maximum or strict and value == maximum))):
            verdict = "outside bar"
        else:
            verdict = "within bar"
        results[metric] = {
            "value": value, "verdict": verdict, **sample,
            "sample_unit": "save" if metric in populations else "cell",
            "minimum_arm_samples": minimum_arm_samples, "minimum_metric_samples": minimum_metric_samples,
            "limitations": limitations,
            "requirement": bar.get("requirement", reference["requirement"]),
        }
        if occupancy_bar := bar.get("reference_from"):
            per_save_ms = reference["measurements"][occupancy_bar]["max"]
            results[metric]["design_reference"] = reference["contended_saves_per_second"] * per_save_ms / 1000
    return results


def cell_report(root, cell, cases, conflicts, occupancy, contract, *, vault_at_target):
    reference = contract.references["served-write-load"]
    rate = reference["contended_saves_per_second"] if cell == "contended" else None
    clients = reference["contended_clients"] if rate is not None else (2 if conflicts else 1)
    ordinary_tools = contract.bar("ordinary-write-warm").operations
    server = runtime._SERVERS[root.resolve()]
    fence_id = str(uuid.uuid4())
    occupancy.observed.clear()
    rows, overlay, first, last, wal_frames, wal_unavailable = run_script(
        root, server, cell, cases, conflicts, rate=rate, clients=clients, fence_id=fence_id,
    )
    wall, cpu_before, _, before = first
    end, cpu_after, last_unix, end_metrics = last
    began, committed, ready = overlay
    observed = [record for logged, record in occupancy.observed.copy()
                if wall < logged <= end and record["request_id"] != fence_id]
    by_request = defaultdict(list)
    for record in observed:
        if record["request_id"] is not None:
            by_request[record["request_id"]].append({key: record[key] for key in ("execution", "site", "elapsed_ms", "cpu_ms")})
    store_ms = sum(record["elapsed_ms"] for record in observed) if observed else None
    store_cpu_ms = sum(record["cpu_ms"] for record in observed) if observed else None
    outcomes = Counter()
    for row in rows:
        takes = by_request[row.pop("request_id")]
        row["store_service_ms"] = sum(take["elapsed_ms"] for take in takes) if takes else None
        row["store_cpu_ms"] = sum(take["cpu_ms"] for take in takes) if takes else None
        row["store_takes"] = takes
        row["store_service_status"] = (
            "measured" if takes else "correlation missing" if "store.serve" in row["call_spans"] else "unavailable"
        )
        if row["tool"] is None:
            row["worker_after_leaf_status"] = "not applicable"
        elif row["worker_after_leaf_ms"] is not None:
            row["worker_after_leaf_status"] = "measured"
        elif row["committed"] is False:
            row["worker_after_leaf_status"] = "not applicable"
        elif row["committed"] is True:
            row["worker_after_leaf_status"] = "measurement missing"
        else:
            row["worker_after_leaf_status"] = "eligibility unknown"
        if row["replied"] < began:
            row["overlay_window"] = False
        elif ready is not None:
            row["overlay_window"] = row["started"] < ready
        else:
            row["overlay_window"] = True if row["started"] <= committed else None
        row["dispatch_lag_ms"] = (row["dispatched"] - row["scheduled"]) * 1000
        row["client_queue_ms"] = (row["started"] - row["dispatched"]) * 1000
        row["scheduled_ack_ms"] = (row["replied"] - row["scheduled"]) * 1000
        for field in ("scheduled", "dispatched", "started", "replied"):
            row[field + "_ms"] = (row.pop(field) - wall) * 1000
        row["outcome"] = row["code"] or (
            "committed" if row["committed"] is True else "not committed" if row["committed"] is False else "unknown"
        )
        outcomes[row["outcome"]] += 1
    outside = [row for row in rows if row["overlay_window"] is False]
    overlay_unknown = [row for row in rows if row["overlay_window"] is None]
    ordinary = [row for row in outside if row["tool"] in ordinary_tools]
    retries = [row for row in outside if row["code"] is not None or row["terminal_outcome_known"]]
    ordinary_ack = [row["ack_ms"] if row["terminal_outcome_known"] else None for row in ordinary]
    tool_rows = [row for row in rows if row["tool"] is not None]
    conflict_rows = [row for row in rows if row["conflict"] is not None]
    n_committed = sum(row["committed"] is True for row in rows)
    service = [row["store_service_ms"] for row in rows if row["store_service_ms"] is not None]
    mean = statistics.mean(service) if service else None
    process_utilisation = (cpu_after - cpu_before) / (end - wall)
    cpu_bar = reference["measurements"]["process_cpu_per_wall_second"]
    delta = {name: counter_delta(before, end_metrics, f"exomem_{name}_total") for name in (
        "store_publication_refused", "store_thread_corpus_builds", "store_thread_corpus_reconciles",
    )}
    coverage = {field: population(rows, field) for field in (
        "committed", "store_service_ms", "store_queue_wait_ms", "worker_cpu_ms", "scheduled_ack_ms",
    )}
    after_leaf = [row for row in tool_rows if row["worker_after_leaf_status"] in ("measured", "measurement missing")]
    coverage["worker_after_leaf_ms"] = population(
        after_leaf, "worker_after_leaf_ms",
        unknown_eligibility=sum(row["worker_after_leaf_status"] == "eligibility unknown" for row in tool_rows),
    )
    coverage["records_routing_calls"] = population(tool_rows, "records_routing_calls")
    populations = {
        "store_occupancy_per_committed_save_ms": coverage["committed"],
        "store_cpu_per_committed_save_ms": coverage["committed"],
        "worker_cpu_per_committed_save_ms": coverage["committed"],
        "store_service_p95_ms": coverage["store_service_ms"],
        "store_queue_wait_p95_ms": coverage["store_queue_wait_ms"],
        "worker_after_leaf_p95_ms": coverage["worker_after_leaf_ms"],
        "scheduled_ack_p95_ms": coverage["scheduled_ack_ms"],
        "ordinary_write_warm_p95_ms": {
            "measured_samples": sum(value is not None for value in ordinary_ack),
            "known_eligible_samples": len(ordinary),
            "unknown_eligibility_samples": sum(row["tool"] in ordinary_tools for row in overlay_unknown),
        },
        "retry_share_outside_overlay": {
            "measured_samples": len(retries), "known_eligible_samples": len(outside),
            "unknown_eligibility_samples": len(overlay_unknown),
        },
        "conflict_outcomes": {
            "measured_samples": sum(row["terminal_outcome_known"] for row in conflict_rows),
            "known_eligible_samples": len(conflict_rows), "unknown_eligibility_samples": 0,
        },
    }
    report = {
        "state": "measured", "arm": "baseline", "samples": rows, "outcomes": dict(outcomes),
        "scripted_saves": len(cases), "measurement_coverage": coverage,
        "call_span_summary": call_span_summary(rows),
        "call_span_scope": "Each span includes any nested work. Durations across span names can overlap.",
        "after_leaf_scope": "Elapsed time from successful leaf return to reply, including the terminal filter on the store thread.",
        "overlay_change": {"start_ms": (began - wall) * 1000, "commit_ms": (committed - wall) * 1000,
                           "ready_ms": None if ready is None else (ready - wall) * 1000},
        "wal_sample": {"source": "writer passive checkpoint at cell end",
                       "unix_seconds": last_unix if wal_frames is not None else None,
                       "unavailable_reason": wal_unavailable},
        "summary": {
            "attempted": len(rows), "committed": n_committed, "wall_seconds": end - wall,
            "configured_saves_per_second": rate, "configured_clients": clients,
            "process_cpu_per_wall_second": process_utilisation,
            "interpreter_saturated": process_utilisation > cpu_bar["max"] if rate is not None else None,
            "designed_interpreter_load": (cpu_bar["min"] <= process_utilisation <= cpu_bar["max"]
                                          if rate is not None else None),
            "store_occupancy_per_wall_second": store_ms / ((end - wall) * 1000) if store_ms is not None else None,
            "store_occupancy_per_committed_save_ms": store_ms / n_committed if n_committed and store_ms is not None else None,
            "store_cpu_per_committed_save_ms": store_cpu_ms / n_committed if n_committed and store_cpu_ms is not None else None,
            "worker_cpu_per_committed_save_ms": sum(row["worker_cpu_ms"] for row in rows) / n_committed if n_committed else None,
            "store_service_cv": statistics.stdev(service) / mean if len(service) > 1 and mean else None,
            "store_service_mean_ms": mean,
            "store_service_p95_ms": p95(row["store_service_ms"] for row in rows),
            "store_queue_wait_p95_ms": p95(row["store_queue_wait_ms"] for row in rows),
            "worker_after_leaf_p95_ms": p95(row["worker_after_leaf_ms"] for row in rows),
            "ack_p95_ms": p95(row["ack_ms"] for row in rows),
            "scheduled_ack_p95_ms": p95(row["scheduled_ack_ms"] for row in rows),
            "ordinary_write_warm_p95_ms": p95(ordinary_ack),
            "retry_share_outside_overlay": sum(row["code"] in ACCEPTED_REFUSALS for row in retries) / len(retries) if retries else None,
            "outside_overlay_samples": len(outside),
            "unknown_overlay_samples": len(overlay_unknown),
            "wal_frames_at_cell_end": wal_frames,
            "wal_frame_limit": runtime.CHECKPOINT_WAL_PAGES,
            "publication_refusals": delta["store_publication_refused"],
            "store_thread_corpus_builds": delta["store_thread_corpus_builds"],
            "store_thread_corpus_reconciles": delta["store_thread_corpus_reconciles"],
            "conflict_outcomes": {kind: sorted(row["outcome"] for row in rows if row["conflict"] == kind)
                                  for kind in ("same_title", "same_page")} if conflicts else None,
            "filter_fallback_by_reason": None, "advice_fallback_by_reason": None,
            "advice_unavailable_by_reason": None, "cut_replies": None,
            "cut_replies_by_reason": None, "whole_saves_by_reason": None,
        },
    }
    report["measurements"] = baseline_measurements(
        cell, report["summary"], populations, contract, scripted_saves=len(cases), vault_at_target=vault_at_target,
    )
    return report


def test_baseline_latency_bar_requires_a_complete_population():
    contract = load_contract()
    reference = contract.references["served-write-load"]
    metric = "ordinary_write_warm_p95_ms"
    bar = contract.bar("ordinary-write-warm")
    summary = dict.fromkeys(reference["measurements"]) | {metric: bar.threshold_ms - 1, "wal_frame_limit": 1}
    arm_minimum = reference["saves_per_arm_min"]

    def verdict(measured, eligible, unknown, saves=arm_minimum):
        samples = [{"ack_ms": 1}] * measured + [{"ack_ms": None}] * (eligible - measured)
        populations = {metric: population(samples, "ack_ms", unknown_eligibility=unknown)}
        return baseline_measurements(
            "uncontended", summary, populations, contract, scripted_saves=saves, vault_at_target=True,
        )[metric]["verdict"]

    minimum = bar.min_samples
    assert verdict(minimum, minimum, 0) == "within bar"
    assert verdict(minimum, minimum, 0, arm_minimum - 1) == "partial"
    assert verdict(minimum - 1, minimum - 1, 0) == "partial"
    assert verdict(minimum, minimum + 1, 0) == "partial"
    assert verdict(minimum, minimum, 1) == "partial"


def test_queue_wait_verdict_requires_the_designed_load_and_service_spread():
    contract = load_contract()
    reference = contract.references["served-write-load"]
    metric = "store_queue_wait_p95_ms"
    bar = reference["measurements"][metric]
    summary = dict.fromkeys(reference["measurements"]) | {
        metric: bar["max"] - 1, "wal_frame_limit": 1,
    }

    def verdict(spread, at_designed_load):
        measured = dict(summary, store_service_cv=spread, designed_interpreter_load=at_designed_load)
        return baseline_measurements(
            "contended", measured, {}, contract, scripted_saves=reference["saves_per_arm_min"], vault_at_target=True,
        )[metric]["verdict"]

    assert verdict(bar["max_service_cv"], True) == "within bar"
    assert verdict(bar["max_service_cv"] + 1, True) == "partial"
    assert verdict(bar["max_service_cv"], False) == "partial"


def test_the_overlay_window_on_the_s1_arm_reads_against_its_own_limit():
    contract = load_contract()
    reference = contract.references["served-write-load"]
    metric = "overlay_window_ms"
    limit = contract.bar(reference["measurements"][metric]["max_from_bar"]).threshold_ms
    summary = dict.fromkeys(reference["measurements"]) | {
        "wal_frame_limit": 1, "store_service_cv": None, "designed_interpreter_load": True,
    }

    def verdict(window_ms):
        return baseline_measurements(
            "contended", summary | {metric: window_ms}, {}, contract,
            scripted_saves=reference["saves_per_arm_min"], vault_at_target=True, stage="S1",
        )[metric]["verdict"]

    assert verdict(limit) == "within bar", "one window per cell must reach a verdict"
    # The task 1.4 harness will record a window that never ends as the rest of its half,
    # which is past this limit.
    assert verdict(limit + 1) == "outside bar"


@pytest.mark.skipif(not REPORT, reason="Explicit load drill")
@pytest.mark.timeout(int(os.environ.get("EXOMEM_SERVED_WRITE_DRILL_TIMEOUT_SECONDS", "5400")))
def test_served_write_load(stored, monkeypatch):  # noqa: F811
    monkeypatch.delenv("EXOMEM_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("EXOMEM_DISABLE_METRICS", raising=False)
    contract = load_contract()
    reference = contract.references["served-write-load"]
    target = contract.references[reference["load_target"]]
    pages = int(os.environ.get("EXOMEM_READERS_DRILL_PAGES", target["pages_min"]))
    links = min(pages, int(os.environ.get("EXOMEM_ADMISSION_DRILL_LINKS", target["hub_links_min"])))
    saves = int(os.environ.get("EXOMEM_SERVED_WRITE_DRILL_SAVES", reference["saves_per_arm_min"]))
    assert pages > 0 and links > 0 and saves >= 5 and saves % 5 == 0
    vault_at_target = pages >= target["pages_min"] and links >= target["hub_links_min"]
    report = {
        "schema_version": 2, "pages": pages, "hub_links": links, "host": host_identity(),
        "units_per_page": int(os.environ.get("EXOMEM_ADMISSION_DRILL_UNITS", "0")),
        "target_reached": vault_at_target and saves >= reference["saves_per_arm_min"],
        "cells": {},
    }
    if os.environ.get("GITHUB_ACTIONS") == "true":
        report["runner"] = {key.lower(): os.environ.get(key) for key in (
            "RUNNER_NAME", "RUNNER_OS", "RUNNER_ARCH", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_SHA",
        )}
    report_path = Path(REPORT)
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
        commit_linked(writer, pages, hub_links=links, link_cycle_pages=pages)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Seed compiled observation targets.",
            puts=tuple(observation_page(index) for index in range(saves // 5)),
        ))
        project(writer, stored)
    report["seeded_collections"] = store_rows(stored, "SELECT COUNT(*) FROM collections")[0][0]
    assert report["seeded_collections"] > 1
    (stored / DISK_REFRESH).parent.mkdir(exist_ok=True)
    logger = logging.getLogger(runtime.__name__)
    level = logger.level
    occupancy = Occupancy()
    logger.addHandler(occupancy)
    logger.setLevel(logging.DEBUG)
    instrument_save_phases(monkeypatch, stored)
    try:
        with store_thread(stored):
            projections = projector.Projector(stored)
            projections.start()
            try:
                for cell in reference["cells"]:
                    cases = list(script(cell, saves, pages))
                    for case in cases:
                        if case.operation == "file_owned_edit":
                            (stored / case.arguments["path"]).write_text("# Lamp\n\nThe lamp burns.\n", encoding="utf-8")
                    call(stored, "remember", **remember(f"Survey warm-up {cell}"))
                    derived(stored)
                    conflicts = conflict_pairs(stored) if cell == "conflict" else ()
                    report["cells"][cell] = cell_report(
                        stored, cell, cases, conflicts, occupancy, contract, vault_at_target=vault_at_target,
                    )
                    report_path.write_text(json.dumps(report, indent=2) + "\n")
                    assert not store_rows(stored, "SELECT 1 FROM store_pages WHERE path LIKE ? OR path LIKE ? LIMIT 1",
                                          f"{DISK_EDIT}%", f"{DISK_REFRESH}%")
                    assert any("steadily" in path.read_text(encoding="utf-8") for path in
                               stored.glob(f"{DISK_EDIT} {cell} *.md")), cell
                    if cell != "conflict":
                        deadline = time.monotonic() + 1800
                        while True:
                            with closing(connection.open_reader(connection.store_path(stored))) as reader:
                                if rederive.read(reader).state == rederive.CURRENT:
                                    break
                            assert time.monotonic() < deadline, "the overlay registry did not settle"
                            time.sleep(1)
            finally:
                projections.stop()
    finally:
        logger.removeHandler(occupancy)
        logger.setLevel(level)

    for cell in report["cells"].values():
        samples = cell["samples"]
        assert len(samples) >= saves
        assert cell["measurement_coverage"]["records_routing_calls"]["measured_samples"] > 0
        assert cell["measurement_coverage"]["worker_after_leaf_ms"]["measured_samples"] > 0
        assert "store_thread.preflight" in cell["call_span_summary"]
        assert "store_thread.store_commit" in cell["call_span_summary"]
        for operation in ("observe", "remember", "edit", "refresh", "file_owned_edit"):
            assert any(row["operation"] == operation and row["committed"] is True and row["store_takes"]
                       for row in samples), (operation, cell["outcomes"])
    rows = report["cells"]["conflict"]["samples"]
    for conflict, expected in CONFLICT_REFUSALS.items():
        pair = [row for row in rows if row["conflict"] == conflict]
        assert sum(row["committed"] is True for row in pair) == 1, (conflict, [row["code"] for row in pair])
        assert sum(row["committed"] is False for row in pair) == 1, conflict
        refusals = [row["code"] for row in pair if row["code"]]
        assert len(refusals) == 1 and refusals[0] in expected, (conflict, refusals)
    if os.environ.get("EXOMEM_SERVED_WRITE_DRILL_REQUIRE_TARGET"):
        assert report["target_reached"], "the generated vault or the sample count missed the drill target"
