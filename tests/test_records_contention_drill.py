"""The contended Records cell of the store load drill.

OpenSpec serve-records-reads-from-the-last-commit, design Proof. One service holds a Records collection at each
size while a synthetic maintenance job runs units back to back, some longer than the mutation timeout. The
saver targets the vault's rate in the linked collection, which the inspection and the title lookup read again,
and the report measures the rate it commits; the page's collection keeps its stated size. Several
clients read without pause, one of them restricted. The owners rotate a filtered page, a title lookup and an
inspection of link counts: a page
read joins the outer snapshot and never compares commits, so the other two are the reads that read again.
Two arms alternate, with readers and without, so that readers' cost to a save shows as a paired difference.
An idle cell reads the same bars with no job and no saves. The test reports measurements; it asserts none,
so a bar that a stage has not reached yet reads as its "before". Separate store-mode cells
compare write and import costs with main and measure the class-dense Records query.
Dispatched through `.github/workflows/store-load-drill.yml`.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import random
import statistics
import threading
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest import mock
from uuid import NAMESPACE_URL, uuid5

import pytest
from test_collection_store_importer import ndjson, write_source
from test_collection_store_migration import stop_writer
from test_collection_store_service import CID, MAPPING, OWNER, SOURCE, call, imported, runtime
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401  (the pytest fixture)
from test_records_read_routes_agree import LINKED, a_collection_with_a_link
from test_records_reads_last_commit import a_collection_with_title_lookup
from test_vault_store_migration import vault  # noqa: F401  (the pytest fixture)
from test_vault_store_read_write import stored  # noqa: F401  (the pytest fixture)
from test_vault_store_rederive import project
from test_vault_store_served import store_thread

from evermatter import access, call_spans, page_ids
from evermatter.cli_ops import OpError
from evermatter.collection_store import capability, connection, importer
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import policy
from evermatter.governance.principal import ClientBinding, RequestPrincipal, request_scope
from evermatter.vault_store import derivation, mode, write

STORE_REPORT = "EVERMATTER_STORE_RECORDS_DRILL_REPORT"
CLASS_REPORT = "EVERMATTER_STORE_RECORDS_CLASS_REPORT"
BASE_REPORT = "EVERMATTER_STORE_RECORDS_DRILL_BASE_REPORT"
IMPORT_ROWS = 5_000

RESTRICTED = RequestPrincipal(audience_id="drill-restricted-caller", surface="mcp")
NOT_MEASURED = {"status": "not_measured"}


def setting(name, default):
    return type(default)(os.environ.get(f"EVERMATTER_RECORDS_DRILL_{name}", default))


def load_rows(root, have, want):
    """Import rows `have`..`want` of the generated collection, and wait for the import to finish."""
    write_source(root, ndjson({"title": f"Drill row {i}", "count": i} for i in range(have, want)), SOURCE)
    job = imported(root, mode="start", source_ref=SOURCE, format="ndjson", mapping=MAPPING)
    while imported(root, mode="status", continuation=job["continuation"])["state"] == "running":
        time.sleep(0.5)


def percentile(values, share):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))] if ordered else None


def paired_interval(repeats, *, resamples=2000, seed=0):
    """The mean per-case difference between two arms' saves, with a bootstrap 95% interval.

    ``repeats`` holds one (readers, no readers) pair of save lists per repeat. A case is one
    scheduled save of one repeat, so a pair never joins saves of two repeats or policy windows;
    a repeat's longer arm leaves its extra saves unpaired, and the report counts them.
    """
    pairs = [a - b for readers, without in repeats for a, b in zip(readers, without, strict=False)]
    unpaired = sum(abs(len(readers) - len(without)) for readers, without in repeats)
    if len(pairs) < 3:
        return {"status": "too_few_pairs", "pairs": len(pairs), "unpaired": unpaired}
    pick = random.Random(seed)
    means = sorted(statistics.fmean(pick.choices(pairs, k=len(pairs))) for _ in range(resamples))
    low, high = means[int(0.025 * resamples)], means[int(0.975 * resamples)]
    return {"status": "measured", "pairs": len(pairs), "unpaired": unpaired,
            "mean_ms": statistics.fmean(pairs),
            "low_ms": low, "high_ms": high, "includes_zero": low <= 0 <= high}


def traced(work):
    """``work``'s result or error with the spans it recorded, so that a refused read still shows its route and exit."""
    token = f"records-drill-{threading.get_ident()}"
    handle = call_spans.MCP_CALL_TOKEN.set(token)
    result = error = None
    try:
        result = work()
    except Exception as raised:  # noqa: BLE001 - every outcome is a measurement
        error = raised
    finally:
        spans = call_spans.pop_call_spans(token)
        call_spans.MCP_CALL_TOKEN.reset(handle)
    return result, error, spans


def outcome(error):
    if isinstance(error, (OpError, CollectionStoreError)):
        return error.code
    return type(error).__name__


class Cell:
    """One timed cell: the clients, the saver and the maintenance job, and what each recorded."""

    def __init__(self, service, rows, *, contended, readers, seconds, clients, saves_per_second):
        self.root, self.server = service.root, runtime._server(service.root)
        self.manager = service.manager
        self.rows, self.contended, self.readers = rows, contended, readers
        self.seconds, self.clients, self.rate = seconds, clients, saves_per_second
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.reads, self.saves, self.units = [], [], []
        self.policy_changed_at = None
        self.wal_frames_held = 0  # the most frames that a snapshot kept the store thread from copying
        self.coordinator_gets = []  # seconds each passive coordinator read held the one slot that they share
        self.refusal_examples = {}  # the first message of each refusal code, so a count can be read as a cause

    def queries(self, principal):
        """The reads one client rotates through, by kind."""
        if principal is RESTRICTED:
            # A restricted caller's safe projection offers neither `title` nor `count`.
            return {"page": dict(action="query", collection=CID, columns=["record_id"], limit=100)}
        return {
            "page": dict(action="query", collection=CID, columns=["title"], limit=100,
                         filters=[{"column": "count", "op": "gte", "value": max(0, self.rows - 90)}]),
            "title": dict(action="find_title", title="Lead"),
            "inspect": dict(action="inspect", collection=LINKED),
        }

    def read(self, principal, kind, arguments):
        started = time.monotonic()
        reply, error, spans = traced(lambda: call_as(self.root, principal, arguments))
        if error is not None:
            code, returned = outcome(error), None
        elif reply.get("coverage") == "unavailable":
            # Title lookup reports failure as a normal reply with a fixed diagnostics schema.
            code, returned = reply.get("diagnostics", {}).get("code") or "unavailable", None
        else:
            code, returned = "ok", len(reply.get("rows", reply.get("matches", ())))
        phases = [(span["name"].split("@", 1)[0], span) for span in spans]
        gate_wait = next((span["ms"] for name, span in phases if name == "store.reader_wait"), None)
        beside = [span.get("fields", {}) for name, span in phases if name == "store.read_beside"]
        # A fallback records both spans. The read reached the queue route if its store call says so.
        if any(span.get("fields", {}).get("read") for name, span in phases if name == "store.call"):
            route = "queue"
        elif any(fields.get("served") for fields in beside):
            route = "snapshot"
        elif any(fields.get("refused") for fields in beside):
            route = "snapshot_refused"
        else:
            route = "unobserved"
        with self.lock:
            self.reads.append({
                "client": "restricted" if principal is RESTRICTED else "owner", "kind": kind,
                "ms": (time.monotonic() - started) * 1000, "outcome": code, "rows": returned,
                "gate_wait_ms": gate_wait,
                "read_again": sum(span["count"] for name, span in phases
                                  if name.startswith("store.read_again.")),
                "route": route,
                "exits": sorted(name.removeprefix("store.read_exit.") for name, _ in phases
                                if name.startswith("store.read_exit.")),
                "after_policy_change": self.policy_changed_at is not None,
            })
            if code != "ok":
                self.refusal_examples.setdefault(code, str(error or reply.get("summary", code))[:240])

    def client(self, principal):
        for kind, arguments in itertools.cycle(self.queries(principal).items()):
            if self.stop.is_set():
                return
            self.read(principal, kind, arguments)

    def saver(self):
        interval, next_at, number = 1 / self.rate, time.monotonic(), 0
        while not self.stop.is_set():
            number += 1
            # A save into the page's collection would grow it past its stated size, and past the Records row
            # allowance at the largest size. The linked collection moves a commit under both reads that read again.
            started = time.monotonic()
            try:
                reply = call(self.root, "record_memory", action="append", collection=LINKED, why="drill save",
                             item={"title": f"Drill save {id(self)}-{number}"})
                code = reply["outcome"]
            except Exception as error:  # noqa: BLE001 - every outcome is a measurement
                code = outcome(error)
            finished = time.monotonic()
            with self.lock:
                self.saves.append({"ms": (finished - started) * 1000, "outcome": code, "finished_at": finished,
                                   "collection": LINKED})
                self.wal_frames_held = max(self.wal_frames_held, self.server._wal_pending)
            next_at += interval
            self.stop.wait(max(0.0, next_at - time.monotonic()))

    def job(self):
        """Units back to back: most short, every fifth one longer than the mutation timeout."""
        longer = self.manager._mutation_timeout_seconds * 1.5
        number = 0
        while not self.stop.is_set():
            number += 1
            length = longer if number % 5 == 0 else 0.05
            try:
                self.server.call(lambda length=length: time.sleep(length), wake_maintenance=False)
            except Exception as error:  # noqa: BLE001 - a unit the service refused is a measurement
                with self.lock:
                    self.units.append({"refused": outcome(error)})
                continue
            with self.lock:
                self.units.append({"seconds": length})

    def timed_coordinator_reads(self):
        """Time each passive GET to the coordinator: it holds the sole slot that every read's samples share."""
        from evermatter import writer_lease

        read_json = writer_lease.LeaseCoordinatorClient._read_json
        cell = self

        def timed(client, request):
            started = time.monotonic()
            try:
                return read_json(client, request)
            finally:
                if request.get_method() == "GET":
                    with cell.lock:
                        cell.coordinator_gets.append(time.monotonic() - started)

        return mock.patch.object(writer_lease.LeaseCoordinatorClient, "_read_json", timed)

    def run(self):
        with self.timed_coordinator_reads():
            self._run()

    def _run(self):
        # The owner clients share release authority but each has its own reader-gate identity.
        principals = []
        if self.readers:
            principals = [
                replace(OWNER, client_binding=ClientBinding("https://issuer.invalid", f"drill-owner-{i}"))
                for i in range(self.clients - 1)
            ]
            principals.append(RESTRICTED)
        threads = [threading.Thread(target=self.client, args=(principal,)) for principal in principals]
        if self.contended:
            threads += [threading.Thread(target=self.saver), threading.Thread(target=self.job)]
        self.started_at = time.monotonic()
        for thread in threads:
            thread.start()
        try:
            self.stop.wait(self.seconds / 2)
            if self.contended:
                # A policy change lands mid-cell: an Access exclusion that names nothing the reads touch.
                # Mark the change first, so no read counted before it can have seen the exclusion.
                self.policy_changed_at = time.monotonic()
                access.access_config_path(self.root).write_text("excluded: ['Unrelated/**']\n", encoding="utf-8")
            self.stop.wait(self.seconds / 2)
        finally:
            self.stopped_at = time.monotonic()
            self.stop.set()
            for thread in threads:
                thread.join(timeout=self.seconds + 120)
            access.access_config_path(self.root).unlink(missing_ok=True)

    def summary(self):
        def latency(kind):
            """Percentiles over the reads of one kind that answered."""
            times = [read["ms"] for read in self.reads if read["outcome"] == "ok" and read["kind"] == kind]
            return {"p50": percentile(times, 0.5), "p95": percentile(times, 0.95),
                    "max": max(times, default=None), "samples": len(times)}

        def save_rate(start, end):
            """Count saves acknowledged as committed during this window, in all and per collection. The paged
            collection takes no saves, so its rate is zero by construction; it stays in the report beside the
            linked collection's, so each read kind's refusals read against the rate on its own collection."""
            seconds = end - start
            committed = Counter(save["collection"] for save in self.saves
                                if save["outcome"] == "committed" and start <= save["finished_at"] < end)
            return {
                "seconds": seconds, "committed": committed.total(),
                "committed_per_second": committed.total() / seconds,
                "by_collection": {collection: {
                    "committed": committed[collection], "committed_per_second": committed[collection] / seconds,
                } for collection in (CID, LINKED)},
            }

        def routes_by_client(reads):
            """Count the reads of each client by route."""
            return {client: dict(Counter(read["route"] for read in reads
                                         if read["client"] == client))
                    for client in sorted({read["client"] for read in reads})}

        save_rates = {"cell": save_rate(self.started_at, self.stopped_at)}
        routes = {"cell": routes_by_client(self.reads)}
        if self.policy_changed_at is not None:
            save_rates["before_policy_change"] = save_rate(self.started_at, self.policy_changed_at)
            save_rates["after_policy_change"] = save_rate(self.policy_changed_at, self.stopped_at)
            routes["before_policy_change"] = routes_by_client(
                [read for read in self.reads if not read["after_policy_change"]])
            routes["after_policy_change"] = routes_by_client(
                [read for read in self.reads if read["after_policy_change"]])
        exits = Counter(exit for read in self.reads if read["route"] == "queue" for exit in read["exits"] or ["none"])
        return {
            "rows": self.rows, "cell": "contended" if self.contended else "idle",
            "arm": "readers" if self.readers else "no readers", "seconds": self.seconds,
            "reads": len(self.reads), "reads_by_outcome": dict(Counter(read["outcome"] for read in self.reads)),
            # The refusal-code bar includes every observed route.
            "reads_refused_collection_store_busy": sum(read["outcome"] == "COLLECTION_STORE_BUSY" for read in self.reads),
            "reads_by_route": dict(Counter(read["route"] for read in self.reads)),
            # Task 2.4 reads the owner's row before the policy change. From the change on, the
            # Access exclusion sends every read to the queue route, the owner's included, until
            # task 4.2.
            "reads_by_client_and_route": routes,
            "queued_reads_by_exit_reason": dict(exits),
            "queued_reads_by_exit_reason_after_policy_change": dict(Counter(
                exit for read in self.reads if read["route"] == "queue" and read["after_policy_change"]
                for exit in read["exits"] or ["none"])),
            "query_release_changed": sum(read["outcome"] == "QUERY_RELEASE_CHANGED" for read in self.reads),
            # A commit on another collection refuses nothing, and a commit on the read's own collection makes it
            # read again until its deadline. Interpret the refusal share at the measured commit rate.
            "query_release_changed_share": (sum(read["outcome"] == "QUERY_RELEASE_CHANGED" for read in self.reads)
                                            / len(self.reads) if self.reads else None),
            "reads_that_read_again": sum(read["read_again"] > 0 for read in self.reads),
            "read_again_tries": sum(read["read_again"] for read in self.reads),
            # Only the kinds whose sessions compare commits can read again; a page read that shows zero here
            # measures nothing about the bar.
            "reads_by_kind": {kind: {
                "reads": len(group), "outcomes": dict(Counter(read["outcome"] for read in group)),
                "reads_that_read_again": sum(read["read_again"] > 0 for read in group),
                "read_again_tries": sum(read["read_again"] for read in group),
            } for kind in sorted({read["kind"] for read in self.reads})
                for group in [[read for read in self.reads if read["kind"] == kind]]},
            "query_busy": sum(read["outcome"] == "QUERY_BUSY" for read in self.reads),
            "refusal_examples": self.refusal_examples,
            # The page reads alone: a title or inspect read has its own cost and would blur the page's bar.
            "filtered_page_ms": latency("page"),
            "read_ms_by_kind": {kind: latency(kind) for kind in sorted({read["kind"] for read in self.reads})},
            "saves": len(self.saves), "saves_by_outcome": dict(Counter(save["outcome"] for save in self.saves)),
            "target_saves_per_second": self.rate if self.contended else 0,
            "acknowledged_commit_rates": save_rates,
            "save_ms": {"p50": percentile([s["ms"] for s in self.saves], 0.5),
                        "p95": percentile([s["ms"] for s in self.saves], 0.95)},
            "units": len(self.units), "units_refused": sum("refused" in unit for unit in self.units),
            "reader_gate_wait_ms_p95": percentile(
                [read["gate_wait_ms"] for read in self.reads if read["gate_wait_ms"] is not None], 0.95),
            "wal_frames_held_by_snapshots": self.wal_frames_held,
            # The sole slot that passive coordinator reads share caps the reads per second that any number of
            # clients can complete: one second over (reads' GETs per read x seconds per GET). Counts come from
            # the same instrument as the cell's reads; a transport that serialises requests adds its own wait.
            "coordinator_gets": len(self.coordinator_gets),
            "coordinator_get_ms_mean": (statistics.fmean(self.coordinator_gets) * 1000
                                        if self.coordinator_gets else None),
            "coordinator_gets_per_read": len(self.coordinator_gets) / len(self.reads) if self.reads else None,
            "sourced_append_refusals": {**NOT_MEASURED, "reason": "the cell saves no sourced append"},
        }


def call_as(root, principal, arguments):
    from evermatter import commands, writer_lease

    command = next(command for command in commands.product_commands_for("mcp") if command.name == "record_memory")
    with request_scope(principal):
        return writer_lease.invoke_command(command, root, **arguments)


def serialised_coordinator(monkeypatch):
    """Let several reader threads reach the fixture's coordinator, whose test transport takes one request at a time.

    Without it a concurrent status call fails inside the transport, and the drill would count that as a refusal.
    """
    import urllib.request

    transport, lock = urllib.request.urlopen, threading.Lock()

    def urlopen(request, timeout):
        with lock:
            return transport(request, timeout)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)


@pytest.mark.skipif(not os.environ.get("EVERMATTER_RECORDS_DRILL_REPORT"), reason="Explicit load drill")
def test_records_contention_drill(service, monkeypatch):  # noqa: F811
    serialised_coordinator(monkeypatch)
    report_path = Path(os.environ["EVERMATTER_RECORDS_DRILL_REPORT"])
    sizes = [int(size) for size in os.environ.get("EVERMATTER_RECORDS_DRILL_ROWS", "5000,100000").split(",")]
    options = dict(seconds=setting("SECONDS", 60.0), clients=setting("CLIENTS", 8),
                   saves_per_second=setting("SAVES_PER_SECOND", 2.4))
    repeats = setting("REPEATS", 3)
    report = {"sizes": sizes, "options": options, "repeats": repeats, "cells": [], "paired_save_latency": {}}
    a_collection_with_a_link(service.root)
    a_collection_with_title_lookup(service.root)
    have = 1  # the fixture's first row
    for rows in sizes:
        loading = time.monotonic()
        load_rows(service.root, have, rows)
        have = rows
        report["cells"].append({"rows": rows, "cell": "load", "seconds": time.monotonic() - loading})
        paired = []
        for _ in range(repeats):
            arms = []
            for readers in (True, False):  # interleaved, so a load swing reaches both arms alike
                cell = Cell(service, rows, contended=True, readers=readers, **options)
                cell.run()
                report["cells"].append(cell.summary())
                arms.append([save["ms"] for save in cell.saves])
            paired.append(tuple(arms))
        report["paired_save_latency"][str(rows)] = paired_interval(paired)
        for _ in range(repeats):
            idle = Cell(service, rows, contended=False, readers=True, **options)
            idle.run()
            report["cells"].append(idle.summary())
        report_path.write_text(json.dumps(report, indent=2, default=str))
    assert report["cells"], "the drill measured nothing"


@contextmanager
def store_records_writer(root, monkeypatch):
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    assert mode.store_mode_for_reads(root)
    stop_writer()
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle, request_scope(OWNER):
        yield CollectionWriter(root, handle)


def create_store_records(writer, title):
    cid = str(uuid5(NAMESPACE_URL, f"evermatter-store-records-drill:{title}"))
    manifest = f"Knowledge Base/Records/{title}/_collection.md"
    text = sqlite_text(manifest_text()).replace(CID, cid).replace("title: Work", f"title: {title}")
    writer.create_collection(manifest, text, why="load drill", scaffold=False)
    return cid


def latency_series(samples, *, ceiling_ms, share, observations=None):
    assert samples and min(samples) > 0
    observed = percentile(samples if observations is None else observations, share)
    return {"samples_ms": samples, "p50_ms": statistics.median(samples), "min_ms": min(samples),
            "bar": True, "ceiling_ms": ceiling_ms, "percentile": share * 100, "observed_ms": observed,
            "verdict": "observed-within-bar" if observed <= ceiling_ms else "failed"}


def measured_store_import(root, cid, monkeypatch):
    """Keep the importer's own single-boundary timings after the job clears its activity."""
    timed = importer._timed
    batch_holds, running_status = [], []
    eof_timed = threading.Event()

    def observe(writer, job_id, batch, before, after):
        timed(writer, job_id, batch, before, after)
        if batch.rows and after is not None and after is not before:
            batch_holds.append(after["hold_ms"])
        if batch.eof:
            eof_timed.set()

    with monkeypatch.context() as patch:
        patch.setattr(importer, "_timed", observe)
        start = time.monotonic()
        job = imported(root, collection=cid, mode="start", source_ref=SOURCE, format="ndjson", mapping=MAPPING)
        assert job["state"] == "running"
        while True:
            status_start = time.monotonic()
            status = imported(root, collection=cid, mode="status", continuation=job["continuation"])
            now = time.monotonic()
            if status["state"] != "running":
                break
            running_status.append((now - status_start) * 1000)
            assert now - start < 600, "the Records import did not reach a terminal state"
            time.sleep(0.02)
        assert status["state"] == "complete" and status["rows"]["imported"] == IMPORT_ROWS, status
        assert eof_timed.wait(10), "the terminal batch did not report its timing"
    assert batch_holds and running_status
    return {"import_ms": (now - start) * 1000, "batch_holds_ms": batch_holds,
            "running_status_ms": running_status, "imported_rows": status["rows"]["imported"]}


@pytest.mark.skipif(not os.environ.get(STORE_REPORT), reason="Explicit store-mode Records load drill")
def test_store_records_without_class_scope(stored, monkeypatch):  # noqa: F811
    serialised_coordinator(monkeypatch)
    repeats = setting("REPEATS", 3)
    assert repeats >= 3, "the Records comparison needs at least three samples"
    root = stored
    assert not policy.load(root).scopes
    data = ndjson({"title": f"Imported row {index}", "count": index} for index in range(IMPORT_ROWS))
    write_source(root, data, SOURCE)
    with store_records_writer(root, monkeypatch) as writer:
        collections = [create_store_records(writer, f"Load Drill {index}") for index in range(repeats)]
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "load drill",
            binaries=(write.BinaryRecord(SOURCE, hashlib.sha256(data).hexdigest(), len(data)),),
        ))
        project(writer, root)
        derivation.drain(root, writer)

    samples = []
    with store_thread(root, startup_seconds=120, shutdown_seconds=120):
        for cid in collections:
            sample = measured_store_import(root, cid, monkeypatch)
            midpoint = IMPORT_ROWS // 2
            query = {"action": "query", "collection": cid, "columns": ["count"], "limit": 1,
                     "filters": [{"column": "title", "op": "eq", "value": f"Imported row {midpoint}"}]}
            original, = call(root, "record_memory", **query)["rows"]
            assert original["count"] == midpoint and page_ids.is_page_id(original["id"])
            start = time.monotonic()
            result = call(root, "record_memory", action="update", collection=cid, item_id=original["id"],
                          changes={"count": -1}, why="load drill edit")
            sample["edit_by_id_ms"] = (time.monotonic() - start) * 1000
            assert result["outcome"] == "committed", result
            edited, = call(root, "record_memory", **query)["rows"]
            assert edited["count"] == -1 and edited["id"] != original["id"]
            samples.append(sample)
    # The archived Records design's load target defines these bounds. Compare independent runs and judge
    # the hold and status bars from every individual observation, including the slowest requests.
    cells = {
        "edit by opaque ID": latency_series([sample["edit_by_id_ms"] for sample in samples],
                                            ceiling_ms=300, share=0.95),
        f"{IMPORT_ROWS}-row import": latency_series([sample["import_ms"] for sample in samples],
                                                   ceiling_ms=30_000, share=1),
        "longest single import batch hold": latency_series(
            [max(sample["batch_holds_ms"]) for sample in samples], ceiling_ms=500, share=0.99,
            observations=[hold for sample in samples for hold in sample["batch_holds_ms"]],
        ),
        "status during import": latency_series(
            [statistics.median(sample["running_status_ms"]) for sample in samples], ceiling_ms=250, share=0.95,
            observations=[poll for sample in samples for poll in sample["running_status_ms"]],
        ),
    }
    Path(os.environ[STORE_REPORT]).write_text(json.dumps({
        "mode": "store", "class_scope": False, "rows": IMPORT_ROWS, "repeats": repeats,
        "runs": samples, "cells": cells,
    }, indent=2))


@pytest.mark.skipif(not os.environ.get(BASE_REPORT), reason="Explicit merge-base Records comparison")
def test_store_records_merge_base_acceptance():
    from test_vault_store_graph_readers import judge_against_base

    path = Path(os.environ[STORE_REPORT])
    report, base = (json.loads(candidate.read_text()) for candidate in (path, Path(os.environ[BASE_REPORT])))
    for key in ("mode", "class_scope", "rows", "repeats"):
        assert report[key] == base[key]
    assert report["cells"] and report["cells"].keys() == base["cells"].keys()
    report["cells"] = judged = judge_against_base(report, base)
    path.write_text(json.dumps(report, indent=2))
    regressed = {name: cell for name, cell in judged.items() if cell["acceptance"] == "regression"}
    assert not regressed, f"store-mode Records cells slower than the merge base: {regressed}"


@pytest.mark.skipif(not os.environ.get(CLASS_REPORT), reason="Explicit store-mode Records class drill")
@pytest.mark.parametrize("size", [5_000, 100_000])
def test_store_records_class_dense(stored, monkeypatch, size):  # noqa: F811
    from test_vault_store_read_write import put
    from test_vault_store_readers import EXTERNAL, restrict_external

    from evermatter import memory_refs
    from evermatter.governance import egress
    from evermatter.vault_store import rederive, sensitivity_lineage

    root = stored
    source_paths = {
        "classified": "Knowledge Base/Sources/Classified Drill Source.md",
        "released": "Knowledge Base/Sources/Released Drill Source.md",
    }
    repeats = setting("REPEATS", 3)
    assert repeats >= 3, "the Records class drill needs at least three samples"
    with store_records_writer(root, monkeypatch) as writer:
        cid = create_store_records(writer, "Class Dense Drill")
        for kind, path in source_paths.items():
            label = "sensitivity: [health]\n" if kind == "classified" else ""
            body = (
                f"---\ntitle: Drill Source {kind}\ntype: source\nexomem_id: {memory_refs.new_id()}\n"
                f"{label}---\n\nDrill data.\n"
            )
            write.commit(writer, put(path, body.encode()))
        # A preserved Source binds its stored bytes and still needs its filing at the vault path.
        project(writer, root)
        derivation.drain(root, writer)

        after = writer.inspect_collection(cid)["lifecycle_guards"]["expected_container_hash"]
        for kind, path in source_paths.items():
            indices = (index for index in range(size) if (index % 4 == 0) == (kind == "classified"))
            while batch := list(itertools.islice(indices, 500)):
                result = writer.bulk_upsert_records(
                    cid, rows=[{"item": {"title": f"Drill row {index}", "count": index}} for index in batch],
                    why="load drill", source=path, expected_container_hash=after,
                )
                assert result["committed"] and result["counts"]["inserted"] == len(batch), result["counts"]
                after = result["after_container_hash"]

        while sensitivity_lineage.settle(root, writer) == rederive.ADVANCED:
            pass
        assert sensitivity_lineage.pending(writer.connection, root) == rederive.IDLE
        total, current, classified = writer.connection.execute(
            "SELECT count(*), count(l.item_id), count(s.item_id) FROM item_rows r "
            "JOIN collections c ON c.collection_id = r.collection_id "
            "LEFT JOIN sensitivity_items l ON l.key = ? || r.row_id "
            "AND l.content = r.row_version || ':' || c.manifest_version "
            "LEFT JOIN sensitivity_support s ON s.item_id = l.item_id AND s.class = ? AND s.basis = ? "
            "WHERE r.collection_id = ?",
            (sensitivity_lineage.row_key(""), "health", sensitivity_lineage.CITED, cid),
        ).fetchone()
        assert (total, current, classified) == (size, size, size // 4)

    restrict_external(root, 'sensitivity: ["health"]')
    assert len(policy.load(root).class_scope_ids) == 1 and egress.caller_restricted(root, principal=EXTERNAL)
    query = {"action": "query", "collection": cid, "columns": ["title", "count"], "sort_by": "count", "limit": 20,
             "filters": [{"column": "count", "op": "gte", "value": 0}]}
    released = list(itertools.islice((index for index in range(size) if index % 4 != 0), query["limit"]))
    samples = []
    with store_thread(root, startup_seconds=120, shutdown_seconds=120):
        owner = call_as(root, OWNER, query)
        assert [row["count"] for row in owner["rows"]] == list(range(query["limit"]))
        for _ in range(repeats):
            start = time.monotonic()
            answer = call_as(root, EXTERNAL, query)
            samples.append((time.monotonic() - start) * 1000)
            assert [(row["count"], row["title"]) for row in answer["rows"]] == [
                (index, f"Drill row {index}") for index in released
            ]
    # The Records load target is p95 for a filtered query with a limit of 100 or less.
    query_latency = latency_series(samples, ceiling_ms=300 if size == 5_000 else 1_000, share=0.95)
    path = Path(os.environ[CLASS_REPORT])
    path.with_name(f"{path.stem}-{size}{path.suffix}").write_text(json.dumps({
        "mode": "store", "layout": "class dense", "rows": total, "current_lineage_rows": current,
        "class_bound_rows": classified, "released_rows": total - classified, "query": query_latency,
    }, indent=2))
    assert query_latency["verdict"] == "observed-within-bar", query_latency
