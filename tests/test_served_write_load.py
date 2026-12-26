"""Measure served saves at the vault store load target (keep-saves-off-the-store-thread, D6)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, replace
from functools import wraps
from pathlib import Path
from threading import Event

import pytest
from test_collection_store_migration import stop_writer
from test_managed_collections_migration import OPERATOR_SECRET, coordinator_url  # noqa: F401
from test_vault_store_graph_readers import (
    CLAIM,
    PAGES,
    commit_linked,
    drill_subprocess_env,
    host_identity,
    linked_page,
)
from test_vault_store_migration import ALPHA, vault  # noqa: F401
from test_vault_store_read_write import put, stored  # noqa: F401
from test_vault_store_rederive import project
from test_vault_store_served import call, commit, derived, store_thread
from test_vault_store_write_path import store_rows

from evermatter import (
    call_spans,
    command_surface,
    metrics,
    relation_registry,
    semantic_contract,
    semantic_writes,
    state_paths,
    vocabulary_delivery,
)
from evermatter.cli_ops import OpError, public_refusal
from evermatter.collection_store import connection, runtime
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import egress
from evermatter.latency_watch import nearest_rank
from evermatter.mutation_terminal import reply_leaf
from evermatter.request_latency_contract import load_contract
from evermatter.vault_store import derivation, projector, read, rederive, write
from evermatter.write_intake import ACCEPTED_REFUSALS, UNCERTAIN_REFUSALS
from evermatter.writer_lease import TRANSIENT_WRITER_CODES, LeaseConfig, LeaseCoordinatorClient

REPORT = os.environ.get("EVERMATTER_SERVED_WRITE_DRILL_REPORT")
WHY = "Measure the served write path on generated data."
DISK_EDIT = "Knowledge Base/Notes/.Drill File"
DISK_REFRESH = "Reference/Drill File"
HALVES = ("A1", "B1", "B2", "A2")
ARMS = {"A": "baseline", "B": "S1"}
WARM_TIMEOUT_SECONDS = 1800
#: How long a client goes on for the receipt of a save that it knows committed.
CUT_REPLY_SECONDS = 60
# The two scripted conflicts have precommit guards. Other failures keep the effect in their reply.
CONFLICT_REFUSALS = {
    "same_title": ("DRAFT_DESTINATION_OCCUPIED", "PATH_GUARD_CHANGED"),
    "same_page": ("STALE_EDIT",),
}
# The warm-up waits out what a caller retries: the accepted refusals and the writer-authority
# refusals that the product classes as transient. A measured save records each one instead.
WARM_RETRIES = ACCEPTED_REFUSALS | TRANSIENT_WRITER_CODES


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


def reply_code(result):
    """The code of a refusal that a write answers in its reply instead of raising; None for any other reply."""
    return (result.get("error") or {}).get("code") or result.get("error_code")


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
            code = reply_code(result)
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
    sync = result.get("sync")
    advice_unavailable = (
        sync.get("reason")
        if isinstance(sync, Mapping) and sync.get("state") == "unavailable"
        else None
    )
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
        "filter_fallback": sorted(
            spans.get("store.terminal_fallback", {}).get("fields", {}).keys() - call_spans.CPU_FIELDS
        ),
        "advice_unavailable": advice_unavailable,
        "cut_reply": (result.get("withheld") or {}).get("reason") if committed is True else None,
    }


def change_overlay(root, cell, monkeypatch, *, worker_writes):
    path = relation_registry.extension_registry_path(root).relative_to(root).as_posix()
    body = ("schema_version: 1\nextensions:\n  drill.signal:\n    parent: relates_to\n"
            f"    description: Harbour survey for the {cell} cell.\n").encode()
    ready_at = {}
    if worker_writes:
        marker = f"<store:{rederive.OVERLAY_REVISION}>"
        finish = semantic_contract._finish_corpus_context_flight

        def published(key, flight):
            if flight.result is not None and flight.census is not None:
                # The census is sorted and its configuration entries precede the generated pages.
                revision = next((kind for name, kind, *_ in flight.census if name == marker), None)
                ready_at.setdefault(revision, time.perf_counter())
            finish(key, flight)

        monkeypatch.setattr(semantic_contract, "_finish_corpus_context_flight", published)
    else:
        settle = rederive.settle

        def settled(root, writer):
            result = settle(root, writer)
            if result == rederive.DONE:
                reflected = rederive.recorded_revisions(writer.connection)[rederive.REGISTRY_REVISION]
                ready_at.setdefault(f"cfg:{reflected}", time.perf_counter())
            return result

        monkeypatch.setattr(rederive, "settle", settled)

    revision = committed = None

    def commit_overlay(writer):
        nonlocal revision, committed
        revision = write.commit(writer, put(path, body)).revision
        committed = time.perf_counter()

    projector.store_thread_runner(root, operation="served_write_drill_overlay")(commit_overlay)

    def timing():
        return committed, ready_at.get(f"cfg:{revision}")

    return timing


def overlay_report(committed, ready, wall, end):
    if ready is not None and ready <= end:
        ready = max(ready, committed)
        state, stop = "ended", ready
    else:
        state, stop, ready = "unfinished", end, None
    return {
        "state": state,
        "commit_ms": (committed - wall) * 1000,
        "ready_ms": None if ready is None else (ready - wall) * 1000,
        "duration_ms": (stop - committed) * 1000,
    }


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


def run_script(root, server, cases, conflicts, *, rate, clients, fence_id, start_overlay=None):
    with ExitStack() as stack:
        workers = [stack.enter_context(ThreadPoolExecutor(max_workers=1)) for _ in range(clients)]
        first = fenced_measurement_point(server, fence_id)
        window = start_overlay() if start_overlay is not None else None
        rows, futures = [], []
        for pair in conflicts:
            scheduled = time.perf_counter()
            active = [workers[i].submit(save, root, case, index, scheduled, time.perf_counter(), i)
                      for i, (index, case) in enumerate(pair)]
            rows.extend(future.result() for future in active)
        start = time.perf_counter()
        for offset, (index, case) in enumerate(cases):
            if rate is not None:
                scheduled = start + offset / rate
                time.sleep(max(0.0, scheduled - time.perf_counter()))
            else:
                scheduled = time.perf_counter()
            client = offset % len(workers)
            future = workers[client].submit(save, root, case, index, scheduled, time.perf_counter(), client)
            futures.append(future)
            if rate is None:
                future.result()
        rows.extend(future.result() for future in futures)
        last, wal_frames, wal_unavailable = end_measurement_point(root, server, fence_id)
    return rows, window, first, last, wal_frames, wal_unavailable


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


def cell_measurements(reference, cell, stage):
    return {metric: bar for metric, bar in reference["measurements"].items()
            if bar.get("cell", cell) == cell and bar.get("stage") in (None, stage)}


def s1_qualification(cells, contract):
    reference = contract.references["served-write-load"]
    stage = ARMS["B"]
    within_bar = 0
    outside_bar, unverified = [], []
    for cell in reference["cells"]:
        measurements = cells.get(cell, {}).get("arms", {}).get(stage, {}).get("measurements", {})
        for metric, bar in cell_measurements(reference, cell, stage).items():
            if not bar.keys() & {"min", "max", "latency_bar", "max_from_bar", "max_from", "max_from_arm", "equal_to_arm"}:
                continue
            verdict = measurements.get(metric, {}).get("verdict", "unavailable")
            if verdict == "within bar":
                within_bar += 1
            else:
                findings = outside_bar if verdict == "outside bar" else unverified
                findings.append({"cell": cell, "metric": metric, "verdict": verdict})
    return {
        "state": "not qualified" if outside_bar else "unverified" if unverified else "qualified",
        "required_bars": within_bar + len(outside_bar) + len(unverified),
        "within_bar": within_bar, "outside_bar": outside_bar, "unverified": unverified,
    }


def paired_request_comparison(halves):
    from membench.outcome.stats import MIN_UNITS
    from recall_parity.scoring import DEFAULT_RESAMPLES, percentile_bootstrap_ci

    baseline, s1 = (
        {row["index"]: row for half in HALVES if half[0] == arm for row in halves[half]["samples"]}
        for arm in ARMS
    )
    cases = sorted(baseline.keys() | s1.keys())
    seed = 0
    metrics = {}
    for field in ("ack_ms", "scheduled_ack_ms", "store_service_ms", "store_queue_wait_ms",
                  "worker_after_leaf_ms", "store_cpu_ms", "worker_cpu_ms"):
        differences = {}
        without_baseline, without_s1 = [], []
        for index in cases:
            a = baseline.get(index, {}).get(field)
            b = s1.get(index, {}).get(field)
            if a is None:
                without_baseline.append(index)
            if b is None:
                without_s1.append(index)
            if a is not None and b is not None:
                differences[index] = b - a
        interval = None
        verdict = "insufficient pairs"
        if len(differences) >= MIN_UNITS:
            low, high = percentile_bootstrap_ci(list(differences.values()), seed=seed)
            interval = [low, high]
            verdict = "no change" if low <= 0 <= high else ("decrease" if high < 0 else "increase")
        metrics[field] = {
            "paired_cases": len(differences), "case_differences": differences,
            "without_baseline_value": without_baseline, "without_s1_value": without_s1,
            "mean_difference": statistics.mean(differences.values()) if differences else None,
            "ci95": interval, "verdict": verdict,
        }
    return {
        "scope": "Per-case S1 minus baseline in this cell on the same runner, in milliseconds.",
        "interval_method": "Percentile bootstrap of the mean over the paired cases.",
        "bootstrap_resamples": DEFAULT_RESAMPLES, "bootstrap_seed": seed,
        "metrics": metrics,
    }


def baseline_measurements(cell, summary, populations, contract, *, scripted_saves, vault_at_target,
                          stage=None, baseline=None):
    reference = contract.references["served-write-load"]
    results = {}
    for metric, bar in cell_measurements(reference, cell, stage).items():
        value = summary[metric]
        sample = populations[metric] if metric in populations else population([summary], metric)
        minimum_arm_samples = reference["saves_per_arm_min"]
        limitations = []
        if not vault_at_target:
            limitations.append("vault below target size")
        if scripted_saves < minimum_arm_samples:
            limitations.append("too few scripted saves for the arm")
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
        comparison = bar.get("equal_to_arm") or bar.get("max_from_arm")
        # Paired counters see the same offered schedule even if the arms use different CPU.
        if (cell == "contended" and not comparison and metric != "process_cpu_per_wall_second"
                and summary["designed_interpreter_load"] is not True):
            limitations.append("the designed interpreter load is unverified")
        baseline_value = baseline[metric]["value"] if comparison and baseline is not None else None
        if comparison and baseline is not None and baseline[metric]["verdict"] != "baseline":
            limitations.append("baseline measurement unavailable")
        if metric == "overlay_window_ms" and summary.get("overlay_window_state") == "unfinished":
            verdict = "outside bar"
        elif value is None:
            verdict = "unavailable"
        elif limitations:
            verdict = "partial"
        elif comparison:
            if baseline is None:
                verdict = "baseline"
            else:
                within = value == baseline_value if "equal_to_arm" in bar else value <= baseline_value
                verdict = "within bar" if within else "outside bar"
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


def half_report(root, cell, cases, conflicts, occupancy, contract, start_overlay):
    reference = contract.references["served-write-load"]
    rate = reference["contended_saves_per_second"] if cell == "contended" else None
    clients = reference["contended_clients"] if rate is not None else (2 if cell == "conflict" else 1)
    server = runtime._SERVERS[root.resolve()]
    fence_id = str(uuid.uuid4())
    occupancy.observed.clear()
    rows, window, first, last, wal_frames, wal_unavailable = run_script(
        root, server, cases, conflicts, rate=rate, clients=clients, fence_id=fence_id, start_overlay=start_overlay,
    )
    wall, cpu_before, _, before = first
    end, cpu_after, last_unix, end_metrics = last
    overlay = overlay_report(*window(), wall, end) if window is not None else None
    observed = [record for logged, record in occupancy.observed.copy()
                if wall < logged <= end and record["request_id"] != fence_id]
    by_request = defaultdict(list)
    for record in observed:
        if record["request_id"] is not None:
            by_request[record["request_id"]].append({key: record[key] for key in ("execution", "site", "elapsed_ms", "cpu_ms")})
    store_ms = sum(record["elapsed_ms"] for record in observed) if observed else None
    store_cpu_ms = sum(record["cpu_ms"] for record in observed) if observed else None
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
        row["overlay_window"] = overlay is not None and (
            overlay["ready_ms"] is None or (row["started"] - wall) * 1000 < overlay["ready_ms"]
        )
        row["dispatch_lag_ms"] = (row["dispatched"] - row["scheduled"]) * 1000
        row["client_queue_ms"] = (row["started"] - row["dispatched"]) * 1000
        row["scheduled_ack_ms"] = (row["replied"] - row["scheduled"]) * 1000
        for field in ("scheduled", "dispatched", "started", "replied"):
            row[field + "_ms"] = (row.pop(field) - wall) * 1000
        row["outcome"] = row["code"] or (
            "committed" if row["committed"] is True else "not committed" if row["committed"] is False else "unknown"
        )
    return {
        "pid": os.getpid(),
        "worker_advice_instrumented": runtime.worker_writes_enabled(),
        "samples": rows, "wall_seconds": end - wall, "process_cpu_seconds": cpu_after - cpu_before,
        "scripted_saves": len(cases), "overlay_change": overlay,
        "configured_saves_per_second": rate, "configured_clients": clients,
        "store_occupancy_ms": store_ms, "store_cpu_ms": store_cpu_ms,
        "wal_frames_at_half_end": wal_frames,
        "wal_sample": {"source": "writer passive checkpoint at half end",
                       "unix_seconds": last_unix if wal_frames is not None else None,
                       "unavailable_reason": wal_unavailable},
        **{name: counter_delta(before, end_metrics, f"exomem_{name}_total") for name in (
            "store_publication_refused", "store_thread_corpus_builds", "store_thread_corpus_reconciles",
        )},
    }


def arm_report(cell, halves, contract, *, stage, vault_at_target, baseline=None):
    rows = [row for half in halves for row in half["samples"]]
    final = halves[-1]
    overlay = final["overlay_change"]
    ordinary_tools = contract.bar("ordinary-write-warm").operations
    reference = contract.references["served-write-load"]
    rate = final["configured_saves_per_second"]
    wal_frames = final["wal_frames_at_half_end"]
    scripted_saves = sum(half["scripted_saves"] for half in halves)
    wall_seconds = sum(half["wall_seconds"] for half in halves)
    process_utilisation = sum(half["process_cpu_seconds"] for half in halves) / wall_seconds
    occupancy = [half["store_occupancy_ms"] for half in halves]
    store_ms = None if None in occupancy else sum(occupancy)
    store_cpu = [half["store_cpu_ms"] for half in halves]
    store_cpu_ms = None if None in store_cpu else sum(store_cpu)
    outside = [row for row in rows if row["overlay_window"] is False]
    ordinary = [row for row in outside if row["tool"] in ordinary_tools]
    retries = [row for row in outside if row["code"] is not None or row["terminal_outcome_known"]]
    ordinary_ack = [row["ack_ms"] if row["terminal_outcome_known"] else None for row in ordinary]
    tool_rows = [row for row in rows if row["tool"] is not None]
    conflict_rows = [row for row in rows if row["conflict"] is not None]
    n_committed = sum(row["committed"] is True for row in rows)
    service = [row["store_service_ms"] for row in rows if row["store_service_ms"] is not None]
    mean = statistics.mean(service) if service else None
    cpu_bar = reference["measurements"]["process_cpu_per_wall_second"]
    cut_replies = Counter(row["cut_reply"] for row in rows if row["cut_reply"] is not None)
    filter_fallback = Counter(reason for row in tool_rows for reason in row["filter_fallback"])
    worker_advice_instrumented = all(half["worker_advice_instrumented"] for half in halves)
    advice_marked = [row for row in tool_rows if row["terminal_outcome_known"] and not row["cut_reply"]]
    advice_unavailable = Counter(
        row["advice_unavailable"] for row in advice_marked if row["advice_unavailable"] is not None
    )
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
            "unknown_eligibility_samples": 0,
        },
        "retry_share_outside_overlay": {
            "measured_samples": len(retries), "known_eligible_samples": len(outside),
            "unknown_eligibility_samples": 0,
        },
        "cut_replies": {
            "measured_samples": sum(row["terminal_outcome_known"] for row in tool_rows),
            "known_eligible_samples": len(tool_rows),
            "unknown_eligibility_samples": 0,
        },
        "conflict_outcomes": {
            "measured_samples": sum(row["terminal_outcome_known"] for row in conflict_rows),
            "known_eligible_samples": len(conflict_rows), "unknown_eligibility_samples": 0,
        },
    }
    report = {
        "state": "measured",
        "outcomes": dict(Counter(row["outcome"] for row in rows)),
        "scripted_saves": scripted_saves, "measurement_coverage": coverage,
        "call_span_summary": call_span_summary(rows),
        "call_span_scope": "Each span includes any nested work. Durations across span names can overlap.",
        "after_leaf_scope": "Elapsed time from successful leaf return to reply, including the terminal filter.",
        "summary": {
            "attempted": len(rows), "committed": n_committed, "wall_seconds": wall_seconds,
            "configured_saves_per_second": rate, "configured_clients": final["configured_clients"],
            "process_cpu_per_wall_second": process_utilisation,
            "interpreter_saturated": process_utilisation > cpu_bar["max"] if rate is not None else None,
            "designed_interpreter_load": (cpu_bar["min"] <= process_utilisation <= cpu_bar["max"]
                                          if rate is not None else None),
            "store_occupancy_per_wall_second": store_ms / (wall_seconds * 1000) if store_ms is not None else None,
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
            "wal_frames_at_cell_end": wal_frames,
            "wal_frame_limit": runtime.CHECKPOINT_WAL_PAGES,
            "publication_refusals": sum(half["store_publication_refused"] for half in halves),
            "store_thread_corpus_builds": sum(half["store_thread_corpus_builds"] for half in halves),
            "store_thread_corpus_reconciles": sum(half["store_thread_corpus_reconciles"] for half in halves),
            "conflict_outcomes": {kind: sorted(row["outcome"] for row in conflict_rows if row["conflict"] == kind)
                                  for kind in CONFLICT_REFUSALS} if conflict_rows else None,
            "filter_fallback_by_reason": {reason: count / len(tool_rows) for reason, count in filter_fallback.items()},
            "advice_unavailable_by_reason": (
                {reason: count / len(advice_marked) for reason, count in advice_unavailable.items()}
                if worker_advice_instrumented and advice_marked else None
            ),
            "advice_reply_unclassified": len(tool_rows) - len(advice_marked) if worker_advice_instrumented else None,
            "cut_replies": sum(cut_replies.values()),
            "cut_replies_by_reason": {reason: count / len(tool_rows) for reason, count in cut_replies.items()},
            "whole_saves_by_reason": None,
            "overlay_window_ms": overlay["duration_ms"],
            "overlay_window_state": overlay["state"],
        },
    }
    report["measurements"] = baseline_measurements(
        cell, report["summary"], populations, contract, scripted_saves=scripted_saves,
        vault_at_target=vault_at_target, stage=stage, baseline=baseline,
    )
    return report


def test_paired_request_comparison_preserves_case_differences_and_missing_values():
    halves = {
        "A1": {"samples": [{"index": 0, "ack_ms": 8}, {"index": 1, "ack_ms": 10}]},
        "B1": {"samples": [{"index": 0, "ack_ms": 5}, {"index": 1, "ack_ms": None}]},
        "B2": {"samples": [{"index": 2, "ack_ms": 2}, {"index": 3, "ack_ms": 7}]},
        "A2": {"samples": [{"index": 2, "ack_ms": 5}, {"index": 3, "ack_ms": None}]},
    }
    metrics = paired_request_comparison(halves)["metrics"]
    ack = metrics["ack_ms"]
    assert ack["case_differences"] == {0: -3, 2: -3}
    assert ack["without_baseline_value"] == [3]
    assert ack["without_s1_value"] == [1]
    assert ack["mean_difference"] == -3 and ack["ci95"] == [-3, -3]
    assert ack["verdict"] == "decrease"
    assert metrics["worker_after_leaf_ms"]["ci95"] is None
    halves["B2"]["samples"][0]["ack_ms"] = 8
    assert paired_request_comparison(halves)["metrics"]["ack_ms"]["verdict"] == "no change"


def test_s1_qualification_requires_every_bounded_measurement():
    contract = load_contract()
    reference = contract.references["served-write-load"]
    cells = {
        cell: {"arms": {"S1": {"measurements": {
            metric: {"verdict": "within bar"} for metric in cell_measurements(reference, cell, "S1")
        }}}}
        for cell in reference["cells"]
    }
    measured = cells["contended"]["arms"]["S1"]["measurements"]
    measured["advice_unavailable_by_reason"]["verdict"] = "unavailable"
    assert s1_qualification(cells, contract)["state"] == "qualified"
    del measured["store_queue_wait_p95_ms"]
    qualification = s1_qualification(cells, contract)
    assert qualification["state"] == "unverified"
    assert qualification["unverified"] == [{"cell": "contended", "metric": "store_queue_wait_p95_ms",
                                            "verdict": "unavailable"}]
    measured["overlay_window_ms"]["verdict"] = "outside bar"
    qualification = s1_qualification(cells, contract)
    assert qualification["state"] == "not qualified"
    assert qualification["outside_bar"] == [{"cell": "contended", "metric": "overlay_window_ms",
                                             "verdict": "outside bar"}]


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


def test_publication_refusals_compare_complete_arms_outside_the_cpu_band():
    contract = load_contract()
    reference = contract.references["served-write-load"]
    metric = "publication_refusals"
    summary = dict.fromkeys(reference["measurements"]) | {
        metric: 1, "wal_frame_limit": 1, "store_service_cv": None, "designed_interpreter_load": False,
    }
    options = {"scripted_saves": reference["saves_per_arm_min"], "vault_at_target": True}
    baseline = baseline_measurements("contended", summary, {}, contract, **options)
    assert baseline[metric]["verdict"] == "baseline"
    for count, expected in ((1, "within bar"), (2, "outside bar")):
        report = baseline_measurements(
            "contended", summary | {metric: count}, {}, contract, stage="S1", baseline=baseline, **options,
        )
        assert report[metric]["verdict"] == expected


def test_the_overlay_window_on_the_s1_arm_reads_against_its_own_limit():
    contract = load_contract()
    reference = contract.references["served-write-load"]
    metric = "overlay_window_ms"
    limit = contract.bar(reference["measurements"][metric]["max_from_bar"]).threshold_ms
    summary = dict.fromkeys(reference["measurements"]) | {
        "wal_frame_limit": 1, "store_service_cv": None, "designed_interpreter_load": True,
    }

    def verdict(window_ms, state="ended"):
        return baseline_measurements(
            "contended", summary | {metric: window_ms, "overlay_window_state": state}, {}, contract,
            scripted_saves=reference["saves_per_arm_min"], vault_at_target=True, stage="S1",
        )[metric]["verdict"]

    assert verdict(limit) == "within bar", "one window per cell must reach a verdict"
    assert verdict(limit + 1) == "outside bar"
    window = overlay_report(11.0, 21.0, wall=10.0, end=20.0)
    assert window["duration_ms"] == 9000
    assert window["ready_ms"] is None
    assert verdict(window["duration_ms"], window["state"]) == "outside bar"


def prepare_seed(root, pages, links, saves):
    stop_writer()
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        writer = CollectionWriter(root, handle)
        write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
        commit_linked(writer, pages, hub_links=links, link_cycle_pages=pages)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Seed compiled observation targets.",
            puts=tuple(observation_page(index) for index in range(saves // 5)),
        ))
        project(writer, root)
        derivation.drain(root, writer)
    (root / DISK_REFRESH).parent.mkdir(exist_ok=True)
    (count,), = store_rows(root, "SELECT COUNT(*) FROM collections")
    assert count > 1
    return count


def save_as_client(root, principal, arguments, *, expected_version):
    """Save as a client does, and return the whole receipt with the number of cut replies before it.

    A reply can say that the save committed and withhold the rest, when the store has no turn left to filter it
    (`terminal_read_not_taken`). The same save sent again with its key returns the receipt. Any other reply without an
    outcome fails, and so does a receipt that does not come in time.
    """
    from test_records_contention_drill import call_as

    arguments = {**arguments, "idempotency_key": f"hub-{uuid.uuid4()}"}
    deadline = time.monotonic() + CUT_REPLY_SECONDS
    cut = 0
    while "outcome" not in (receipt := call_as(root, principal, arguments)):
        why = (receipt.get("withheld") or {}).get("reason")
        assert receipt.get("committed") is True and why == "terminal_read_not_taken", receipt
        assert time.monotonic() < deadline, ("the receipt never came", cut, receipt)
        # A replay could itself make a false acknowledgement come true.
        versions = store_rows(root, "SELECT row_version FROM items WHERE collection_id = ? AND item_key = ?",
                              arguments["collection"], arguments["item_key"])
        assert versions == [(expected_version,)], ("stored version before replay", versions, expected_version)
        cut += 1
        time.sleep(0.5)
    assert receipt["outcome"] == "committed", receipt
    return receipt, cut


def lineage_hub_holds(root, pages, links, tmp_path, monkeypatch):
    """Use the production hold instrument while a fenced Records write changes a hub's class."""
    from granted_writer import grant_writer
    from test_collection_store_summary import sqlite_text
    from test_collection_store_writer import CID, manifest_text
    from test_records_contention_drill import call_as
    from test_vault_store_readers import EXTERNAL, restrict_external

    from evermatter import latency_watch, structured_collections
    from evermatter.collection_store import capability, tokens
    from evermatter.governance import store as governance_store
    from evermatter.governance.principal import OWNER_AUDIENCE, owner_principal, request_scope
    from evermatter.vault_store import sensitivity_lineage

    collection = "acdd5def-9d79-4fe9-aaa5-0b125dc5119e"
    row_key = str(uuid.uuid4())
    source_path = "Knowledge Base/Notes/Survey Budget.md"
    manifest = "Knowledge Base/Records/Survey Budget/_collection.md"
    records = sqlite_text(manifest_text()).replace(CID, collection).replace("title: Work", "title: Survey Budget").replace(
        "    count: {type: integer}\n", "    about: {type: link, relation: cites}\n")
    citation = structured_collections.record_ref(collection, row_key)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    stop_writer()
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        writer = CollectionWriter(root, handle)
        with request_scope(owner_principal()):
            writer.create_collection(manifest, records, why=WHY, scaffold=False)
            published = writer.append_record(collection, item_key=row_key, item={"title": "Survey budget"}, why=WHY)
        write.commit(writer, put(source_path, b"---\ntitle: Survey Budget\ntype: note\n"
                                 b"sensitivity: [financial]\n---\n\nThe survey budget.\n"))
        for start in range(0, links, 200):
            puts = []
            for index in range(start, min(start + 200, links)):
                path, body = linked_page(index, pages=pages)
                puts.append(write.PagePut(path, body.replace(b"sources: []", f'sources: ["{citation}"]'.encode())))
            write.commit(writer, write.StoreChange(write.Origin.GOVERNED, WHY, puts=tuple(puts)))
        project(writer, root)
        derivation.drain(root, writer)

    restrict_external(root, 'sensitivity: ["financial"]')
    bound_principal = grant_writer(root, tmp_path, monkeypatch, writable_paths=["Records/**"],
                                   capture_paths=["Knowledge Base/Records/Inbox"], assign_public_vocabulary=True)
    principal = bound_principal(OWNER_AUDIENCE)
    assert egress.caller_restricted(root, principal=principal)
    contract = load_contract()
    bar = next(item for item in contract.bars if item.id == latency_watch.HOLD_BAR_ID)
    interval = 1 / contract.references["served-write-load"]["contended_saves_per_second"]
    watch = latency_watch.Watch(started_at=time.time() - latency_watch.STARTUP_GRACE_SECONDS)
    stop = Event()

    def filter_while_writing():
        counts = Counter()
        cited, _ = linked_page(0, pages=pages)
        with request_scope(bound_principal(EXTERNAL.audience_id)):
            while not stop.is_set():
                try:
                    with read.request_snapshot(root):
                        levels = egress.path_levels(root, egress.release_basis(root), [CLAIM, cited])
                except governance_store.LineageUnsettled:
                    counts["lineage_retry"] += 1
                except governance_store.GovernanceStoreBusy:
                    counts["store_busy"] += 1
                else:
                    assert levels[CLAIM] >= egress.RELEASE_FLOOR
                    counts["answered"] += 1
                stop.wait(interval / 8)
        return counts

    with store_thread(root, startup_seconds=WARM_TIMEOUT_SECONDS, shutdown_seconds=120):
        run = projector.store_thread_runner(root)

        deferred = cut_replies = 0

        def stored_row():
            (version, payload), = store_rows(
                root, "SELECT row_version, payload_hash FROM items WHERE item_key = ?", row_key)
            return version, tokens.item_version(collection, row_key, version, payload)

        def settle():
            nonlocal deferred
            result = rederive.ADVANCED
            deadline = time.monotonic() + WARM_TIMEOUT_SECONDS

            def tick(writer):
                nonlocal result
                result = sensitivity_lineage.settle(root, writer)

            while result == rederive.ADVANCED:
                try:
                    run(tick)
                except projector.BoundaryBusy:
                    # Requests go first, and background work tries again. The hold bar judges how long a hold lasts.
                    deferred += 1
                    assert time.monotonic() < deadline, ("the store thread never took the lineage batch", deferred)

        settle()
        with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
            patch.setattr(latency_watch, "_HOLDS", watch)
            reads = pool.submit(filter_while_writing)
            try:
                for index in range(bar.min_samples):
                    started = time.monotonic()
                    about = None if index % 2 else f"[[{source_path.removesuffix('.md')}]]"
                    published, cut = save_as_client(root, principal, {
                        "action": "update", "collection": collection, "item_key": row_key, "why": WHY,
                        "changes": {"about": about},
                        "expected_container_hash": published["after_container_hash"],
                        "expected_item_version": published["after_item_hash"],
                    }, expected_version=index + 2)
                    cut_replies += cut
                    # Each save wrote once, and the store holds the version that its receipt names.
                    assert stored_row() == (index + 2, published["after_item_hash"])
                    settle()
                    time.sleep(max(0.0, started + interval - time.monotonic()))
            finally:
                stop.set()
            counts = reads.result()
        row, = call_as(root, owner_principal(), {
            "action": "query", "collection": collection, "item_key": row_key})["rows"]
        assert row.get("about") == about, row
    holds = watch.verdicts()
    assert len(holds) == 1, holds
    return {"layout": "class hub", "linked_pages": links, "publications": bar.min_samples,
            "filtering_reads": dict(counts), "filtering_read_attempts": sum(counts.values()),
            "cut_replies": cut_replies, "deferred_batches": deferred, **holds[0]}


def check_lineage_hub(hold, contract):
    limit = contract.references["served-write-load"]["measurements"]["cut_replies"]["max"]
    assert hold["cut_replies"] <= limit, hold
    assert hold["verdict"] == "observed-within-bar", hold
    attempts = hold["filtering_read_attempts"]
    assert attempts >= 100 and hold["filtering_reads"].get("answered", 0) > 0, hold
    assert hold["filtering_reads"].get("lineage_retry", 0) / attempts <= 0.01, hold


def warm_half(root, half, cell):
    warm_case = Save("remember", "remember", remember(f"Survey warm-up {cell} {half[-1]}"))
    deadline = time.monotonic() + WARM_TIMEOUT_SECONDS
    derived(root, seconds=WARM_TIMEOUT_SECONDS)
    while True:
        try:
            semantic_contract.warm_corpus_context(root)
        except OpError as error:
            if error.code not in WARM_RETRIES:
                raise
            refusal = error.code
        else:
            now = time.perf_counter()
            result = save(root, warm_case, -1, now, now, 0)
            if result["committed"] is True:
                break
            refusal = result["code"]
            assert refusal in WARM_RETRIES, refusal
        assert time.monotonic() < deadline, ("the save path never warmed", cell, half, refusal)
        time.sleep(0.1)
    derived(root, seconds=WARM_TIMEOUT_SECONDS)
    semantic_contract.warm_corpus_context(root)


def run_half(root, output, cell, half, saves, pages):
    worker_writes = runtime.worker_writes_enabled()
    assert worker_writes == (half[0] == "B")
    script_cases = list(enumerate(script(cell, saves, pages)))
    midpoint = len(script_cases) // 2
    first = half[-1] == "1"
    cases = script_cases[:midpoint] if first else script_cases[midpoint:]
    for _, case in cases:
        if case.operation == "file_owned_edit":
            (root / case.arguments["path"]).write_text("# Lamp\n\nThe lamp burns.\n", encoding="utf-8")

    logger = logging.getLogger(runtime.__name__)
    occupancy = Occupancy()
    logger.addHandler(occupancy)
    logger.setLevel(logging.DEBUG)
    contract = load_contract()
    with pytest.MonkeyPatch.context() as monkeypatch:
        instrument_save_phases(monkeypatch, root)
        with store_thread(root, startup_seconds=WARM_TIMEOUT_SECONDS, shutdown_seconds=120):
            projections = projector.Projector(root)
            projections.start()
            try:
                warm_half(root, half, cell)
                conflicts = ()
                if first and cell == "conflict":
                    conflicts = tuple(
                        tuple((saves + 2 * pair_index + position, case) for position, case in enumerate(pair))
                        for pair_index, pair in enumerate(conflict_pairs(root))
                    )
                start_overlay = None if first else lambda: change_overlay(
                    root, cell, monkeypatch, worker_writes=worker_writes,
                )
                report = half_report(root, cell, cases, conflicts, occupancy, contract, start_overlay)
                pending = output.with_suffix(".writing")
                pending.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                pending.replace(output)
                assert not store_rows(root, "SELECT 1 FROM store_pages WHERE path LIKE ? OR path LIKE ? LIMIT 1",
                                      f"{DISK_EDIT}%", f"{DISK_REFRESH}%")
                for row in report["samples"]:
                    if row["operation"] == "file_owned_edit" and row["committed"] is True:
                        path = root / script_cases[row["index"]][1].arguments["path"]
                        assert "steadily" in path.read_text(encoding="utf-8"), row["index"]
            finally:
                projections.stop()


def measure_half(root, state, arm_dir, vault_id, cell, half, saves, pages, timeout):
    output = arm_dir / f"{half}.json"
    # The placement manifest and single-host custody bind the resolved vault path.
    # Rotate the two independent copies through that path only while the process is stopped.
    (arm_dir / "vault").rename(root)
    (arm_dir / "state").rename(state)
    try:
        process = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), str(root), str(output), cell, half, str(saves), str(pages)],
            env=drill_subprocess_env() | {
                "EVERMATTER_STORE_WRITE_WORKER": "1" if half[0] == "B" else "0",
                "EVERMATTER_WRITER_LEASE_VAULT_ID": vault_id,
                "EVERMATTER_WRITER_LEASE_STATE_DIR": str(arm_dir / "lease"),
                # The product's lease floor and default (`doctor`, `writer_lease`): the fixture's
                # shorter lease lets a starved renewal fence a live save, which no service runs.
                "EVERMATTER_WRITER_LEASE_TTL": "30",
            },
            timeout=timeout, check=False,
        )
        returncode = process.returncode
    except subprocess.TimeoutExpired:
        returncode = None
    finally:
        root.rename(arm_dir / "vault")
        state.rename(arm_dir / "state")
    report = json.loads(output.read_text(encoding="utf-8")) if output.exists() else None
    return report, returncode


def check_paired_cases(cell, halves, saves):
    indices = []
    for arm in ARMS:
        rows = [row for half in HALVES if half[0] == arm for row in halves[half]["samples"]]
        indices.append({row["index"]: (row["operation"], row["conflict"]) for row in rows})
        assert len(indices[-1]) == len(rows) and set(range(saves)) <= indices[-1].keys(), (cell, arm)
        assert any(row["records_routing_calls"] for row in rows), (cell, arm)
        assert any(row["worker_after_leaf_ms"] is not None for row in rows), (cell, arm)
        for operation in ("observe", "remember", "edit", "refresh", "file_owned_edit"):
            assert any(row["operation"] == operation and row["committed"] is True and row["store_takes"]
                       for row in rows), (cell, arm, operation)
        for conflict, expected in CONFLICT_REFUSALS.items() if cell == "conflict" else ():
            pair = [row for row in rows if row["conflict"] == conflict]
            assert sum(row["committed"] is True for row in pair) == 1, (arm, conflict, pair)
            assert sum(row["committed"] is False for row in pair) == 1, (arm, conflict, pair)
            refusals = [row["code"] for row in pair if row["code"]]
            assert len(refusals) == 1 and refusals[0] in expected, (arm, conflict, refusals)
    assert indices[0] == indices[1], cell
    return sorted(indices[0])


def test_a_save_whose_reply_was_cut_gives_its_receipt_to_the_same_save_again(stored, tmp_path, monkeypatch):  # noqa: F811
    """The drill follows a cut reply as a client does, so that way must lead on: the save sent again with its key writes
    nothing more, and its receipt holds the versions that the next save needs."""
    from granted_writer import grant_writer
    from test_collection_store_importer import manifest_text
    from test_vault_store_readers import restrict_external
    from test_vault_store_served import worker_writes

    from evermatter.governance.principal import OWNER_AUDIENCE, owner_principal, request_scope
    from evermatter.vault_store import sensitivity_lineage

    collection, row_key = str(uuid.uuid4()), str(uuid.uuid4())
    stop_writer()
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        writer = CollectionWriter(stored, handle)
        with request_scope(owner_principal()):
            writer.create_collection("Knowledge Base/Records/Survey/_collection.md", manifest_text(
                collection, "Survey", "  natural_key: [title]\n  fields:\n    title: {type: string, required: true}\n"
                "    count: {type: integer}\n"), why=WHY, scaffold=False)
            published = writer.append_record(collection, item_key=row_key, item={"title": "Survey"}, why=WHY)
        project(writer, stored)
        derivation.drain(stored, writer)
        while sensitivity_lineage.settle(stored, writer) == rederive.ADVANCED:
            pass
    restrict_external(stored, 'sensitivity: ["financial"]')
    caller = grant_writer(stored, tmp_path, monkeypatch, writable_paths=["Records/**"],
                          capture_paths=["Knowledge Base/Records/Inbox"], assign_public_vocabulary=True)(OWNER_AUDIENCE)
    assert egress.caller_restricted(stored, principal=caller)
    worker_writes(monkeypatch)
    terminal, refusals = runtime.StoreServer.read_write_terminal, [2]

    def read_write_terminal(server, work):
        if refusals[0]:
            refusals[0] -= 1
            raise runtime.TerminalReadUnavailable("terminal_read_not_taken")
        return terminal(server, work)

    monkeypatch.setattr(runtime.StoreServer, "read_write_terminal", read_write_terminal)
    cuts = []
    with store_thread(stored):
        for count in (1, 2):
            published, cut = save_as_client(stored, caller, {
                "action": "update", "collection": collection, "item_key": row_key, "why": WHY,
                "changes": {"count": count}, "expected_container_hash": published["after_container_hash"],
                "expected_item_version": published["after_item_hash"]}, expected_version=count + 1)
            cuts.append(cut)
    assert cuts[0] >= 1 and cuts[-1] == 0, cuts
    assert store_rows(stored, "SELECT json_extract(values_json, '$.count'), row_version FROM items WHERE item_key = ?",
                      row_key) == [(2, 3)], "a save sent again wrote again, or a save is missing"


@pytest.mark.parametrize("reply", [
    {}, {"committed": False}, {"committed": True}, {"committed": True, "withheld": {"reason": "terminal_filter_failed"}},
    {"committed": True, "outcome": "queued"}, {"committed": True, "withheld": {"reason": "terminal_read_not_taken"}},
], ids=["nothing", "not-committed", "no-reason", "another-reason", "another-outcome", "cut-for-ever"])
def test_the_drill_accepts_no_save_without_its_receipt(monkeypatch, reply):
    import test_records_contention_drill

    monkeypatch.setattr(test_records_contention_drill, "call_as", lambda *_arguments: reply)
    monkeypatch.setattr(sys.modules[__name__], "CUT_REPLY_SECONDS", 0)
    with pytest.raises(AssertionError):
        save_as_client(None, None, {}, expected_version=2)


def test_a_cut_reply_must_have_committed_before_replay(monkeypatch):
    import test_records_contention_drill

    sends = []

    def send(*args):
        sends.append(args)
        if len(sends) == 1:
            return {"committed": True, "withheld": {"reason": "terminal_read_not_taken"}}
        return {"outcome": "committed"}

    monkeypatch.setattr(test_records_contention_drill, "call_as", send)
    monkeypatch.setattr(sys.modules[__name__], "store_rows", lambda *_: [(len(sends),)])
    with pytest.raises(AssertionError, match="before replay"):
        save_as_client(None, None, {"collection": "list", "item_key": "row"}, expected_version=2)
    assert len(sends) == 1


def test_the_hub_judges_cut_replies_by_the_served_write_contract():
    contract = load_contract()
    limit = contract.references["served-write-load"]["measurements"]["cut_replies"]["max"]
    hold = {"verdict": "observed-within-bar", "filtering_read_attempts": 100, "filtering_reads": {"answered": 100}}
    check_lineage_hub(hold | {"cut_replies": limit}, contract)
    with pytest.raises(AssertionError, match="cut_replies"):
        check_lineage_hub(hold | {"cut_replies": limit + 1}, contract)


@pytest.mark.skipif(not REPORT, reason="Explicit load drill")
@pytest.mark.timeout(int(os.environ.get("EVERMATTER_SERVED_WRITE_DRILL_TIMEOUT_SECONDS", "5400")))
def test_served_write_load(stored, tmp_path, monkeypatch, coordinator_url):  # noqa: F811
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_METRICS", raising=False)
    contract = load_contract()
    reference = contract.references["served-write-load"]
    target = contract.references[reference["load_target"]]
    pages = int(os.environ.get("EVERMATTER_READERS_DRILL_PAGES", target["pages_min"]))
    links = min(pages, int(os.environ.get("EVERMATTER_ADMISSION_DRILL_LINKS", target["hub_links_min"])))
    saves = int(os.environ.get("EVERMATTER_SERVED_WRITE_DRILL_SAVES", reference["saves_per_arm_min"]))
    assert pages > 0 and links > 0 and saves >= 5 and saves % 5 == 0
    vault_at_target = pages >= target["pages_min"] and links >= target["hub_links_min"]
    report = {
        "schema_version": 3, "pages": pages, "hub_links": links, "host": host_identity(),
        "units_per_page": int(os.environ.get("EVERMATTER_ADMISSION_DRILL_UNITS", "0")),
        "target_reached": vault_at_target and saves >= reference["saves_per_arm_min"],
        "half_order": HALVES,
        "state": "partial", "cells": {},
    }
    if os.environ.get("GITHUB_ACTIONS") == "true":
        report["runner"] = {key.lower(): os.environ.get(key) for key in (
            "RUNNER_NAME", "RUNNER_OS", "RUNNER_ARCH", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_SHA",
        )}
    report_path = Path(REPORT)
    report["qualification"] = s1_qualification(report["cells"], contract)
    report["seeded_collections"] = prepare_seed(stored, pages, links, saves)
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    state = state_paths.state_store_root()
    seed_config = LeaseConfig.from_env()
    assert seed_config.url == coordinator_url
    seed_fence = LeaseCoordinatorClient(seed_config).collection_store_fence()
    assert seed_fence.enrolled
    seed = tmp_path / "served-seed"
    seed.mkdir()
    stored.rename(seed / "vault")
    state.rename(seed / "state")
    try:
        for cell in reference["cells"]:
            cell_dir = tmp_path / cell
            vault_ids = {}
            for arm in ARMS:
                shutil.copytree(seed, cell_dir / arm)
                vault_ids[arm] = f"served-write-drill-{cell}-{arm}"
                operator = LeaseCoordinatorClient(replace(seed_config, vault_id=vault_ids[arm], token=OPERATOR_SECRET))
                fence = operator.transition_collection_store_fence(expected_generation=0, store_id=seed_fence.store_id)
                assert fence.generation == seed_fence.generation
            halves = {}
            cell_report = report["cells"][cell] = {"state": "partial", "halves": halves, "process_exits": {}}
            for half in HALVES:
                data, returncode = measure_half(
                    stored, state, cell_dir / half[0], vault_ids[half[0]], cell, half, saves, pages, timeout=3600,
                )
                if data is not None:
                    halves[half] = data
                cell_report["process_exits"][half] = "timed out" if returncode is None else returncode
                report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                assert returncode == 0 and data is not None, (cell, half, returncode)
            cell_report["paired_case_indices"] = check_paired_cases(cell, halves, saves)
            arms = {}
            for arm, name in ARMS.items():
                arms[name] = arm_report(
                    cell, [halves[half] for half in HALVES if half[0] == arm], contract,
                    stage=name, vault_at_target=vault_at_target,
                    baseline=arms["baseline"]["measurements"] if arm == "B" else None,
                )
            cell_report.update(state="measured", arms=arms, comparison=paired_request_comparison(halves))
            report["qualification"] = s1_qualification(report["cells"], contract)
            report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            shutil.rmtree(cell_dir)
    finally:
        (seed / "vault").rename(stored)
        (seed / "state").rename(state)
    if vault_at_target:
        hold = lineage_hub_holds(stored, pages, links, tmp_path, monkeypatch)
        report["lineage_hub_holds"] = hold
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        check_lineage_hub(hold, contract)
    report["state"] = "measured"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if os.environ.get("EVERMATTER_SERVED_WRITE_DRILL_REQUIRE_TARGET"):
        assert report["target_reached"], "the generated vault or the sample count missed the drill target"


if __name__ == "__main__":
    root, output, cell, half, saves, pages = sys.argv[1:]
    run_half(Path(root), Path(output), cell, half, int(saves), int(pages))
