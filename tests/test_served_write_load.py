"""Measure served saves at the vault store load target (keep-saves-off-the-store-thread, D6)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import statistics
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import dataclass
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

from exomem import call_spans, command_surface, metrics, relation_registry
from exomem.cli_ops import public_refusal
from exomem.collection_store import connection, runtime
from exomem.collection_store.writer import CollectionWriter
from exomem.latency_watch import nearest_rank
from exomem.mutation_terminal import reply_leaf
from exomem.request_latency_contract import load_contract
from exomem.vault_store import projector, read, rederive, write
from exomem.write_intake import ACCEPTED_REFUSALS

REPORT = os.environ.get("EXOMEM_SERVED_WRITE_DRILL_REPORT")
WHY = "Measure the served write path on generated data."
DISK_EDIT = "Knowledge Base/Notes/.Drill File"
DISK_REFRESH = "Reference/Drill File"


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
    if committed is None and (result.get("state") or operational.get("state")) == "committed":
        committed = True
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
        "request_id": request_id, "scheduled": scheduled, "dispatched": dispatched, "started": started, "replied": replied,
        "ack_ms": (replied - started) * 1000, "worker_cpu_ms": worker_cpu_ms,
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


def measurement_point(server, fence_id):
    # A queue take runs after the preceding request or tick logged its full occupancy.
    with command_surface.mcp_request_correlation(fence_id):
        return server.call(lambda: (time.perf_counter(), time.process_time(), time.time(), metrics.snapshot()),
                           read_only=True, wake_maintenance=False)


def run_script(root, server, cell, cases, conflicts, *, rate, clients, fence_id):
    stop = Event()
    with ExitStack() as stack:
        overlay_pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        workers = [stack.enter_context(ThreadPoolExecutor(max_workers=1)) for _ in range(clients)]
        first = measurement_point(server, fence_id)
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
            last = measurement_point(server, fence_id)
        finally:
            stop.set()
    return rows, overlay.result(), first, last


def counter_delta(before, after, name):
    # The registry creates counters on first increment. An absent series has no increments.
    def value(snapshot):
        return next((entry["value"] for entry in snapshot["counters"] if entry["name"] == name), 0)

    return value(after) - value(before)


def p95(values):
    known = sorted(value for value in values if value is not None)
    return nearest_rank(known, 95) if known else None


def baseline_measurements(cell, summary, contract):
    reference = contract.references["served-write-load"]
    results = {}
    for metric, bar in reference["measurements"].items():
        if bar.get("cell", cell) != cell or bar.get("stage") is not None:
            continue
        value = summary[metric]
        minimum, maximum = bar.get("min"), bar.get("max")
        strict = False
        if linked := bar.get("latency_bar"):
            declared = contract.bar(linked)
            maximum, strict = declared.threshold_ms, declared.comparison == "<"
        if ceiling := bar.get("max_from"):
            maximum = summary[ceiling]
        if value is None:
            verdict = "unavailable"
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
            "value": value, "verdict": verdict,
            "requirement": bar.get("requirement", reference["requirement"]),
        }
        if occupancy_bar := bar.get("reference_from"):
            per_save_ms = reference["measurements"][occupancy_bar]["max"]
            results[metric]["design_reference"] = reference["contended_saves_per_second"] * per_save_ms / 1000
    return results


def cell_report(root, cell, cases, conflicts, occupancy, contract):
    reference = contract.references["served-write-load"]
    rate = reference["contended_saves_per_second"] if cell == "contended" else None
    clients = reference["contended_clients"] if rate is not None else (2 if conflicts else 1)
    ordinary_tools = contract.bar("ordinary-write-warm").operations
    server = runtime._SERVERS[root.resolve()]
    fence_id = str(uuid.uuid4())
    occupancy.observed.clear()
    rows, overlay, first, last = run_script(root, server, cell, cases, conflicts, rate=rate, clients=clients, fence_id=fence_id)
    wall, cpu_before, first_unix, before = first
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
        row["overlay_window"] = row["replied"] >= began and (ready is None or row["started"] < ready)
        row["dispatch_lag_ms"] = (row["dispatched"] - row["scheduled"]) * 1000
        row["client_queue_ms"] = (row["started"] - row["dispatched"]) * 1000
        row["scheduled_ack_ms"] = (row["replied"] - row["scheduled"]) * 1000
        for field in ("scheduled", "dispatched", "started", "replied"):
            row[field + "_ms"] = (row.pop(field) - wall) * 1000
        row["outcome"] = row["code"] or ("committed" if row["committed"] is True else "unknown")
        outcomes[row["outcome"]] += 1
    outside = [row for row in rows if not row["overlay_window"]]
    n_committed = sum(row["committed"] is True for row in rows)
    service = [row["store_service_ms"] for row in rows if row["store_service_ms"] is not None]
    mean = statistics.mean(service) if service else None
    process_utilisation = (cpu_after - cpu_before) / (end - wall)
    cpu_max = reference["measurements"]["process_cpu_per_wall_second"]["max"]
    delta = {name: counter_delta(before, end_metrics, f"exomem_{name}_total") for name in (
        "store_publication_refused", "store_thread_corpus_builds", "store_thread_corpus_reconciles",
    )}
    wal = next((entry for entry in end_metrics["gauges"] if entry["name"] == "exomem_store_wal_frames_last_copy"
                and first_unix <= entry["observed_at"] <= last_unix), None)
    report = {
        "state": "measured", "arm": "baseline", "samples": rows, "outcomes": dict(outcomes),
        "measurement_coverage": {field: sum(row[field] is not None for row in rows) for field in (
            "committed", "store_service_ms", "store_queue_wait_ms", "worker_cpu_ms", "worker_after_leaf_ms",
            "records_routing_calls",
        )},
        "overlay_change": {"start_ms": (began - wall) * 1000, "commit_ms": (committed - wall) * 1000,
                           "ready_ms": None if ready is None else (ready - wall) * 1000},
        "summary": {
            "attempted": len(rows), "committed": n_committed, "wall_seconds": end - wall,
            "configured_saves_per_second": rate, "configured_clients": clients,
            "process_cpu_per_wall_second": process_utilisation,
            "interpreter_saturated": process_utilisation > cpu_max if rate is not None else None,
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
            "ordinary_write_warm_p95_ms": p95(row["ack_ms"] for row in outside if row["tool"] in ordinary_tools),
            "retry_share_outside_overlay": sum(row["code"] in ACCEPTED_REFUSALS for row in outside) / len(outside) if outside else None,
            "outside_overlay_samples": len(outside),
            "wal_frames_last_copy": wal["value"] if wal is not None else None,
            "wal_last_copy_unix_seconds": wal["observed_at"] if wal is not None else None,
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
    report["measurements"] = baseline_measurements(cell, report["summary"], contract)
    return report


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
    report = {
        "schema_version": 1, "pages": pages, "hub_links": links, "host": host_identity(),
        "units_per_page": int(os.environ.get("EXOMEM_ADMISSION_DRILL_UNITS", "0")),
        "target_reached": pages >= target["pages_min"] and links >= target["hub_links_min"] and saves >= reference["saves_per_arm_min"],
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
                    report["cells"][cell] = cell_report(stored, cell, cases, conflicts, occupancy, contract)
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
        assert cell["measurement_coverage"]["records_routing_calls"] > 0
        assert cell["measurement_coverage"]["worker_after_leaf_ms"] > 0
        for operation in ("observe", "remember", "edit", "refresh", "file_owned_edit"):
            assert any(row["operation"] == operation and row["committed"] is True and row["store_takes"]
                       for row in samples), (operation, cell["outcomes"])
    rows = report["cells"]["conflict"]["samples"]
    for conflict, expected in (("same_title", ("DRAFT_DESTINATION_OCCUPIED", "PATH_GUARD_CHANGED")),
                               ("same_page", ("STALE_EDIT",))):
        pair = [row for row in rows if row["conflict"] == conflict]
        assert sum(row["committed"] is True for row in pair) == 1, (conflict, [row["code"] for row in pair])
        refusals = [row["code"] for row in pair if row["code"]]
        assert len(refusals) == 1 and refusals[0] in expected, (conflict, refusals)
    if os.environ.get("EXOMEM_SERVED_WRITE_DRILL_REQUIRE_TARGET"):
        assert report["target_reached"], "the generated vault or the sample count missed the drill target"
