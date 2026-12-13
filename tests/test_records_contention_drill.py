"""The contended Records cell of the store load drill.

OpenSpec serve-records-reads-from-the-last-commit, design Proof. One service holds a Records collection at each
size while a synthetic maintenance job runs units back to back, some longer than the mutation timeout. The
saver targets the vault's rate in the linked collection, which the inspection and the title lookup read again,
and the report measures the rate it commits; the page's collection keeps its stated size. Several
clients read without pause, one of them restricted. Owners rotate a filtered page, its SQL equivalent,
a title lookup and an inspection of link counts. The page joins the outer snapshot. The other reads
check their contributors again before release.
Two arms alternate, with readers and without, so that readers' cost to a save shows as a paired difference.
An idle cell reads the same bars with no job and no saves. The test reports measurements; it asserts none,
so a bar that a stage has not reached yet reads as its "before". Dispatched through
`.github/workflows/store-load-drill.yml`.
"""

from __future__ import annotations

import itertools
import json
import os
import random
import statistics
import threading
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest
from test_collection_store_importer import ndjson, write_source
from test_collection_store_service import CID, MAPPING, OWNER, SOURCE, call, imported, runtime
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)
from test_records_read_routes_agree import LINKED, a_collection_with_a_link
from test_records_reads_last_commit import a_collection_with_title_lookup

from evermatter import access, call_spans
from evermatter.cli_ops import OpError
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.governance.principal import ClientBinding, RequestPrincipal, request_scope

pytestmark = pytest.mark.skipif(not os.environ.get("EVERMATTER_RECORDS_DRILL_REPORT"), reason="Explicit load drill")

RESTRICTED = RequestPrincipal(audience_id="drill-restricted-caller", surface="mcp")
NOT_MEASURED = {"status": "not_measured"}


def setting(name, default):
    return type(default)(os.environ.get(f"EVERMATTER_RECORDS_DRILL_{name}", default))


def load_rows(root, have, want):
    """Import rows `have`..`want` of the generated collection, and wait for the import to finish."""
    write_source(root, ndjson({"title": f"Drill row {i}", "count": i} for i in range(have, want)), SOURCE)
    job = imported(root, mode="start", source_ref=SOURCE, format="ndjson", mapping=MAPPING)
    while (status := imported(root, mode="status", continuation=job["continuation"]))["state"] == "running":
        time.sleep(0.5)
    # A stopped import can leave a smaller collection that makes both filters appear fast.
    assert status["state"] == "complete", status["state"]
    assert status["rows"]["imported"] == want - have
    assert status["rows"]["restated_existing"] == 0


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
            "sql": dict(action="query", query={
                "version": 1, "execution_profile": "analytics" if self.rows > 5000 else "interactive",
                "sql": f'SELECT title FROM "ref:{CID}" WHERE count >= {max(0, self.rows - 90)} LIMIT 100',
            }),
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


@pytest.mark.query_deadline
def test_records_contention_drill(service, monkeypatch, tmp_path):  # noqa: F811
    serialised_coordinator(monkeypatch)
    config = tmp_path / "drill-config.json"
    config.write_text(json.dumps({"collections": {"sql_queries": True}}))
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(config))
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
    # Publishing the final large replica is cleanup. A larger mutation allowance would also change the timed job.
    service.stop(deadline=time.monotonic() + 120)
