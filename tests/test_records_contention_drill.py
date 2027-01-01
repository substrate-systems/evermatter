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
so a bar that a stage has not reached yet reads as its "before". Separate store-mode cells
compare write and import costs with main and measure the class-dense Records query.
Dispatched through `.github/workflows/store-load-drill.yml`.

The create cells come last, after every size's other cells (OpenSpec publish-collection-creates-off-boundary,
task 5.1). Before them the drill stops the service, moves the vault's pages into the store, seeds the pages of the
vault load target there and starts the service again with the projector, as the served save drill does. Each
create cell runs the contended Records load with readers and the served save drill's own page saves at its
contended rate, whose saved pages the service derives in the store meanwhile. During that load it makes one routine
create of a new collection with its first row, and the loads go on until the store serves the new collection.
The cell reports the create's answer and request time, and its request's and its cutover's holds of the vault
boundary, each split into its `collection_create.*` spans, its chain walks and the cutover's fence read, replica
hash, manifest discovery and projection scan. It reports the head report's time after the request leaves the
boundary and who held the boundary meanwhile, and each replica copy against the deadline that the code gave it. It
reports the store log's growth, which the Records saves, the page saves, their derived writes and the create all
write, and the saves of each load that committed and the read latency during each copy. It reports the most vaults
copying at once, the peak stage space and each volume's least free space above the reserve. It reports the longest
holds of the vault boundary against the mutation timeout. A create left unserved after its wait ends the create cells, so it
holds no later cell's store. At the end, the report times the service stop and its holds of the vault boundary.

The workflow also runs this module on a "before" ref. Only a release before that change, such as v0.241.0 named in
its `records_base` input, publishes the create under the boundary. Without that input the "before" is the merge
base with main, which already has the change.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import random
import shutil
import statistics
import struct
import tempfile
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from unittest import mock
from uuid import NAMESPACE_URL, uuid5

import pytest
from test_collection_store_importer import ndjson, write_source
from test_collection_store_migration import OPERATOR, stop_writer
from test_collection_store_s1_gate import _until
from test_collection_store_service import (
    CID,
    MAPPING,
    OWNER,
    SOURCE,
    Service,
    call,
    imported,
    runtime,
    store_meta,
)
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401  (the pytest fixture)
from test_records_read_routes_agree import LINKED, a_collection_with_a_link
from test_records_reads_last_commit import a_collection_with_title_lookup
from test_served_write_load import prepare_seed, reply_code, script, warm_half
from test_served_write_load import save as served_save
from test_vault_store_migration import vault  # noqa: F401  (the pytest fixture)
from test_vault_store_read_write import stored  # noqa: F401  (the pytest fixture)
from test_vault_store_rederive import project
from test_vault_store_served import store_thread

from evermatter import __main__ as cli
from evermatter import (
    access,
    call_spans,
    cloud_import,
    mutation_lock,
    page_ids,
    reserved_paths,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import (
    admission,
    authority,
    capability,
    connection,
    importer,
    replica,
    snapshot,
)
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import policy
from evermatter.governance.principal import ClientBinding, RequestPrincipal, request_scope
from evermatter.request_latency_contract import load_contract
from evermatter.vault_store import derivation, mode, projector, write

STORE_REPORT = "EVERMATTER_STORE_RECORDS_DRILL_REPORT"
CLASS_REPORT = "EVERMATTER_STORE_RECORDS_CLASS_REPORT"
BASE_REPORT = "EVERMATTER_STORE_RECORDS_DRILL_BASE_REPORT"
IMPORT_ROWS = 5_000

RESTRICTED = RequestPrincipal(audience_id="drill-restricted-caller", surface="mcp")
NOT_MEASURED = {"status": "not_measured"}
#: A routine create's own check of the acknowledged head, read before the service fixture replaces it: the fixture
#: makes it wait for the renewal so that a test reads one answer, and the drill measures the answer that the service
#: gives. A release before the change has no such check, so this is None there.
CONFIRM_PENDING_CREATE = getattr(admission, "confirm_pending_create", None)
#: How often the create cell samples the write-ahead log and polls for the new collection.
SAMPLE_SECONDS = 0.1
#: The deadline of each stop that the drill makes: a stop publishes the final large replica, after the views that
#: the close drains. A larger mutation allowance would also change the timed job.
STOP_SECONDS = 120.0
#: The create ticks that a create cell reports in full, the last ones: a cutover that keeps failing retries for as
#: long as the cell waits.
CREATE_TICKS_REPORTED = 20
#: The parts of a create's holds that the code does not time itself, as (owner, function, span): the cutover's fence
#: read, replica hash, manifest discovery and projection scan (design D5). The drill times each as a span of the
#: request or store thread tick that calls it. A release without one of these functions leaves that part unmeasured.
CREATE_PART_SPANS = (
    (writer_lease.LeaseCoordinatorClient, "collection_store_fence", "drill.fence_read"),
    (runtime, "installed_replica_sha256", "drill.replica_hash"),
    (authority, "require_new_file_ownership", "drill.manifest_discovery"),
    (authority, "require_projection_ownership", "drill.projection_scan"),
)
#: The wal-index header at the start of a store's "-shm" file, in SQLite's documented format (walformat.html):
#: native byte order, with the page size at byte 14, the frames in the log at byte 16 and the log's salt at byte 32.
#: The same 48 bytes follow it as a second copy, and a reader trusts the header only when both copies match.
WAL_INDEX_HEADER = struct.Struct("=14xHI12x8s8x")
#: The bytes that each log frame adds before its page.
WAL_FRAME_HEADER_BYTES = 24
#: The pause before the create cell sends its create again after a refusal that committed nothing and asks for a
#: retry, as an agent does.
RETRY_SECONDS = 1.0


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


def wal_log(store_path):
    """The store log's frames, frame size and salt from its wal-index header, or None while none reads whole.

    The log file's size alone undercounts: after a checkpoint SQLite writes the log again from its start, so frames
    written into the reused part never grow the file.
    """
    try:
        with open(f"{store_path}-shm", "rb") as index:
            header = index.read(2 * WAL_INDEX_HEADER.size)
    except FileNotFoundError:
        return None
    if len(header) < 2 * WAL_INDEX_HEADER.size or header[:WAL_INDEX_HEADER.size] != header[WAL_INDEX_HEADER.size:]:
        return None  # a writer is between the two copies; the next reading sees the header whole
    page, frames, salt = WAL_INDEX_HEADER.unpack_from(header)
    return frames, WAL_FRAME_HEADER_BYTES + (65536 if page == 1 else page), salt  # 1 encodes 65,536


def frames_written(logs):
    """The frames written to the log across these readings in time order, or None with fewer than two.

    A changed salt means the log started again from its start, so its frames then are all new. Frames written
    between a reading and such a restart are missed, so the count is a lower bound at the sampling interval.
    """
    readings = [log for log in logs if log is not None]
    if len(readings) < 2:
        return None
    return sum(after[0] - before[0] if after[2] == before[2] else after[0]
               for before, after in itertools.pairwise(readings))


def boundary_holds(manager, root, record):
    """A patch that passes each outer hold of ``root``'s vault boundary to ``record`` as the lock times it."""
    lock_path = manager._mutation_coordinator_for(root).lock_path
    record_timing = mutation_lock._record_timing

    def timed(coordinator, timing):
        if coordinator.lock_path == lock_path:
            record(timing)
        return record_timing(coordinator, timing)

    return mock.patch.object(mutation_lock, "_record_timing", timed)


def timed_stop(service, rows, deadline_seconds):
    """Stop the service, timing the stop and each of its holds of the vault boundary (the stop flush's hold).

    It records every outcome and raises none, so a stop on a failure path leaves that failure as the drill's result.
    """
    holds = []
    started = time.monotonic()
    with boundary_holds(service.manager, service.root,
                        lambda timing: holds.append({"ms": timing["hold_ms"], "operation": timing["operation"]})):
        try:
            service.stop(deadline=started + deadline_seconds)
        except Exception as error:  # noqa: BLE001 - every outcome is a measurement
            stopped = outcome(error)
        else:
            stopped = "stopped"
    return {
        "rows": rows, "outcome": stopped, "stop_seconds": time.monotonic() - started,
        "longest_hold_ms": max((hold["ms"] for hold in holds), default=None),
        "longest_holds": sorted(holds, key=lambda hold: hold["ms"], reverse=True)[:5],
    }


def routed(root):
    """The collections that the vault's marker routes to the store. Main's tests lack the service tests' helper."""
    return {entry["collection_id"] for entry in json.loads(authority.read_marker(root))["collections"]}


def create_parts(spans):
    """The spans of one call or tick that split a create's work and holds, by name: its `collection_create.*` parts,
    its chain walks (`collection_store.chain_verify`) and the parts that the drill times (CREATE_PART_SPANS)."""
    return {span["name"]: {"count": span["count"], "ms": span["ms"]} for span in spans
            if span["name"].startswith(("collection_create.", "drill."))
            or span["name"] == "collection_store.chain_verify"}


def tree_bytes(path):
    """The bytes of the files under ``path``; a copy may remove one while this reads."""
    total = 0
    for directory, _, names in os.walk(path):
        for name in names:
            try:
                total += os.lstat(os.path.join(directory, name)).st_size
            except FileNotFoundError:
                pass
    return total


def vaults_copying_peak(copies, end):
    """The most vaults with a replica copy running at one instant: each vault's copy holds its own snapshot."""
    events = sorted(event for copy in copies for event in (
        (copy["started_at"], 1, copy["vault"]), (copy.get("finished_at", end), -1, copy["vault"])))
    running, peak = Counter(), 0
    for _, step, copied in events:  # not `vault`: that name is the imported pytest fixture
        running[copied] += step
        peak = max(peak, sum(count > 0 for count in running.values()))
    return peak


def existing(path):
    while not path.exists():
        path = path.parent
    return path


def views_settled(root):
    """Whether this process's store thread has compared the vault's history pages and published every pending view.

    A started process queues each history page that is outdated, and the largest collection's page can hold the vault
    boundary longer than a save waits. A save sent before the pages publish answers that its outcome is still pending."""
    if runtime._server(root)._history_policy is None:
        return False
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return reader.execute("SELECT 1 FROM projection_state WHERE state='pending' LIMIT 1").fetchone() is None


def store_mode_service(service, monkeypatch, *, pages, links, saves):
    """Move the stopped ``service``'s vault pages into the store and seed the served save drill's pages there, then
    start the service again with the projector, warmed as that drill warms it. Returns the service and projector."""
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.VAULT_STORE_V1})
    # As the served save drill runs: with the suite's corpus cache off, each save builds the whole corpus on the
    # store thread, and at the larger sizes that outlasts the save's wait, so its answer stays pending.
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    with pytest.MonkeyPatch.context() as shell:
        shell.setenv(OPERATOR, "operator")  # the credential that the service fixture's coordinator takes
        assert cli._store_mode_main(["migrate", "--apply", "--why", "records drill", "--vault", str(service.root)]) == 0
    prepare_seed(service.root, pages, links, saves)
    started = Service(service.root, writer_lease.start_server_lifecycle())
    projections = projector.Projector(service.root)
    try:
        _until(lambda: started.manager.status().get("collection_store", {}).get("status") == "admitted", seconds=600)
        projections.start()
        _until(lambda: views_settled(service.root), seconds=600)
        warm_half(service.root, "1", "records-create")
    except BaseException:
        projections.stop()
        timed_stop(started, None, deadline_seconds=STOP_SECONDS)  # the error above is the drill's outcome
        raise
    return started, projections


class PageSaves:
    """The served save drill's own vault save load (`test_served_write_load`): its script of page saves, each through
    its save path, paced at its contended rate across its contended clients.

    One script runs through every create cell, so no two cells make the same save.
    """

    def __init__(self, root, cases, rate, clients):
        self.root, self.cases, self.rate, self.clients = root, enumerate(cases), rate, clients
        self.exhausted = False
        self.scheduled = 0  # the last run's saves that fell due, run or not

    def run(self, stop, record):
        workers = [ThreadPoolExecutor(max_workers=1) for _ in range(self.clients)]
        self.scheduled = 0
        try:
            start = time.perf_counter()
            for offset, (index, case) in enumerate(self.cases):
                scheduled = start + offset / self.rate
                if stop.wait(max(0.0, scheduled - time.perf_counter())):
                    return
                if case.operation == "file_owned_edit":
                    # The vault's own file, written as the served save drill writes it before each half.
                    path = self.root / case.arguments["path"]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("# Lamp\n\nThe lamp burns.\n", encoding="utf-8")
                client = offset % self.clients
                workers[client].submit(self.save, index, case, scheduled, client, record)
                self.scheduled += 1
            self.exhausted = True
        finally:
            for worker in workers:
                # A save queued behind a slow one would start after the cell; one already running ends on its own.
                worker.shutdown(wait=True, cancel_futures=True)

    def save(self, index, case, scheduled, client, record):
        started = time.monotonic()
        try:
            row = served_save(self.root, case, index, scheduled, time.perf_counter(), client)
        except Exception as error:  # noqa: BLE001 - every outcome is a measurement
            row = {"code": outcome(error), "committed": None}
        record({"operation": case.operation, "code": row["code"], "committed": row["committed"],
                "started_at": started, "finished_at": time.monotonic()})

    def summary(self, saves, seconds):
        committed = [save for save in saves if save["committed"] is True]
        times = [(save["finished_at"] - save["started_at"]) * 1000 for save in saves]
        return {
            # A save still queued behind its client's earlier ones when the cell ends never runs.
            "target_saves_per_second": self.rate, "clients": self.clients, "scheduled": self.scheduled,
            "saves": len(saves),
            "committed": len(committed), "committed_per_second": len(committed) / seconds,
            "by_outcome": dict(Counter(save["code"] or {True: "committed", False: "not committed"}.get(
                save["committed"], "unknown") for save in saves)),
            "committed_by_operation": dict(Counter(save["operation"] for save in committed)),
            "ack_ms": {"p50": percentile(times, 0.5), "p95": percentile(times, 0.95)},
            "script_exhausted": self.exhausted,
        }


class CreateProbe:
    """One routine create of a new collection with its first row, made while a cell's load runs, and what it cost.

    It times each replica publication against the deadline that the code passed it, and the snapshot copy inside
    it. `publish_replica` holds the vault boundary throughout; `publish_replica_concurrently` copies outside it.
    It samples the store's write-ahead log and times each outer hold of the vault boundary. It keeps the
    `collection_create.*` spans of the create's request and of each store thread create tick that did work, and
    times each head report check.
    """

    def __init__(self, cell, title, wait_seconds):
        self.cell, self.title, self.wait_seconds = cell, title, wait_seconds
        self.lock = threading.Lock()
        self.local = threading.local()
        self.publications, self.holds, self.wal, self.ticks, self.head_reports = [], [], [], [], []
        self.disk, self.spools = [], set()  # each sample's stage bytes and free bytes; the private copies' spools
        self.request_parts = None  # the last attempt's spans
        self.store_path = connection.store_path(cell.root)
        self.wal_path = Path(f"{self.store_path}-wal")
        # A copy stages in the replica's workspaces and verifies in a private spool in the temporary directory.
        self.workspaces = replica.replica_path(cell.root).parent
        self.volumes = {}  # each volume once, with what it holds
        for role, path in (("store", self.store_path.parent), ("replica and workspaces", self.workspaces),
                           ("private copy spools", Path(tempfile.gettempdir()))):
            self.volumes.setdefault(os.stat(existing(path)).st_dev, (existing(path), []))[1].append(role)
        self.request_ids = []  # one per attempt: a refused attempt committed nothing, so a resend is a new call
        self.refusals = Counter()  # the attempts refused before a commit, by code
        self.first_attempt_at = self.started_at = self.answered_at = self.served_at = self.waited_until = None
        self.reply = self.error = self.collection_id = None
        self.first_rows = None

    def patches(self):
        stack = ExitStack()
        for module, name, wrap in (
            (replica, "publish_replica", self.timed_publication("publish_replica")),
            (replica, "publish_replica_concurrently", self.timed_publication("publish_replica_concurrently")),
            (snapshot, "_collection_fill", self.timed_fill),
            (runtime.StoreServer, "_create_tick", self.timed_tick),
            (reserved_paths, "private_copy_directory", self.tracked_spool),
        ):
            stack.enter_context(mock.patch.object(module, name, wrap(getattr(module, name))))
        for owner, name, span in CREATE_PART_SPANS:
            if hasattr(owner, name):
                stack.enter_context(mock.patch.object(owner, name, call_spans.timed(span)(getattr(owner, name))))
        stack.enter_context(boundary_holds(self.cell.manager, self.cell.root, self.hold))
        if CONFIRM_PENDING_CREATE is not None:
            stack.enter_context(mock.patch.object(admission, "confirm_pending_create",
                                                  self.timed_head_report(CONFIRM_PENDING_CREATE)))
        return stack

    def ours(self, request):
        """Whether a request id is one of this create's attempts: the create's step identity extends the call's own."""
        return request is not None and any(map(request.startswith, self.request_ids))

    def timed_tick(self, tick):
        def timed(server, *args, **kwargs):
            record = {"started_at": time.monotonic(), "holds": []}
            self.local.tick = record
            try:
                result, error, spans = traced(lambda: tick(server, *args, **kwargs))
            finally:
                self.local.tick = None
            record.update(finished_at=time.monotonic(), parts=create_parts(spans))
            if record["parts"] or record["holds"]:  # a tick that only read the head adds nothing
                with self.lock:
                    self.ticks.append(record)
            if error is not None:
                raise error
            return result
        return timed

    def tracked_spool(self, private_copy_directory):
        @contextmanager
        def tracked():
            with private_copy_directory() as private:
                with self.lock:
                    self.spools.add(private)
                try:
                    yield private
                finally:
                    with self.lock:
                        self.spools.discard(private)
        return tracked

    def timed_head_report(self, confirm):
        def timed(*args, **kwargs):
            record = {"started_at": time.monotonic(), "this_create": self.ours(writer_lease.active_mutation_request_id())}
            try:
                return confirm(*args, **kwargs)
            finally:
                record["finished_at"] = time.monotonic()
                with self.lock:
                    self.head_reports.append(record)
        return timed

    def timed_publication(self, function):
        def wrap(publish):
            def timed(*args, deadline, **kwargs):
                started = time.monotonic()
                record = {"function": function, "thread": threading.current_thread().name, "started_at": started,
                          "ceiling_seconds": deadline - started, "fills": [], "vault": str(args[0])}
                with self.lock:
                    self.publications.append(record)
                self.local.publication = record
                try:
                    result = publish(*args, deadline=deadline, **kwargs)
                except BaseException as error:
                    record["outcome"] = outcome(error)
                    raise
                finally:
                    record["finished_at"] = time.monotonic()
                    self.local.publication = None
                record.update(outcome=result.status, commit_seq=result.commit_seq,
                              stopped=getattr(result, "stopped", None))
                return result
            return timed
        return wrap

    def timed_fill(self, fill_for):
        def timed_fill_for(source_path):
            fill, publication = fill_for(source_path), getattr(self.local, "publication", None)

            def timed(destination, check, paced_check):
                record = {"started_at": time.monotonic(), "wal_bytes_at_start": self.wal_bytes(),
                          "log_at_start": wal_log(self.store_path)}
                if publication is not None:
                    publication["fills"].append(record)
                try:
                    return fill(destination, check, paced_check)
                except BaseException as error:
                    record["stopped_by"] = outcome(error)
                    raise
                finally:
                    record["finished_at"], record["wal_bytes_at_end"] = time.monotonic(), self.wal_bytes()
                    record["log_at_end"] = wal_log(self.store_path)
            return timed
        return timed_fill_for

    def hold(self, timing):
        # The store thread runs a request's work in the caller's context, so this names the request on any thread.
        released = time.monotonic()
        record = {
            "started_at": released - timing["hold_ms"] / 1000, "released_at": released, "ms": timing["hold_ms"],
            "operation": timing["operation"], "holder_kind": timing["holder_kind"],
            "thread": threading.current_thread().name, "this_create": self.ours(writer_lease.active_mutation_request_id()),
        }
        if (tick := getattr(self.local, "tick", None)) is not None:
            tick["holds"].append({"ms": record["ms"], "operation": record["operation"]})
        with self.lock:
            self.holds.append(record)

    def wal_bytes(self):
        try:
            return self.wal_path.stat().st_size
        except FileNotFoundError:
            return None

    def sample(self, stop):
        """Sample the log's size and header and the frames that a snapshot kept the store thread from copying."""
        while not stop.wait(SAMPLE_SECONDS):
            reading = (time.monotonic(), self.wal_bytes(), self.cell.server._wal_pending, wal_log(self.store_path))
            with self.lock:
                spools = list(self.spools)
            stage = sum(tree_bytes(entry.path) for entry in os.scandir(self.workspaces)
                        if entry.name.startswith(replica.WORKSPACE_PREFIX)) + sum(map(tree_bytes, spools))
            disk = (reading[0], stage, {device: shutil.disk_usage(path).free
                                        for device, (path, _) in self.volumes.items()})
            with self.lock:
                self.wal.append(reading)
                self.disk.append(disk)

    def store_rows(self, sql, *parameters):
        with closing(connection.open_reader(connection.store_path(self.cell.root))) as reader:
            return reader.execute(sql, parameters).fetchall()

    def served(self):
        return self.collection_id in routed(self.cell.root) and authority.PENDING_CREATE not in store_meta(self.cell.root)

    def run(self, stop):
        stop.wait(self.cell.seconds / 4)  # the readers, the saver and the job run first
        before = {row[0] for row in self.store_rows("SELECT collection_id FROM collections")}
        self.first_attempt_at = time.monotonic()
        while True:
            self.request_ids.append(str(uuid.uuid4()))
            self.started_at = time.monotonic()
            self.reply, self.error, spans = traced(lambda: call(
                self.cell.root, "record_memory", action="append", collection=self.title,
                item={"title": "First row", "count": 1}, why="drill create",
                new_collection={"natural_key": ["title"]}, mutation_request_id=self.request_ids[-1]))
            self.answered_at = time.monotonic()
            self.request_parts = create_parts(spans)
            details = getattr(self.error, "details", None) or {}
            if not (details.get("committed") is False and details.get("status") == "retryable") or (
                    self.answered_at - self.first_attempt_at >= self.wait_seconds):
                break
            self.refusals[outcome(self.error)] += 1
            time.sleep(RETRY_SECONDS)
        made = {row[0] for row in self.store_rows("SELECT collection_id FROM collections")} - before
        self.collection_id = next(iter(made), None)
        self.waited_until = self.answered_at
        if self.collection_id is None:
            return  # refused before its commit: no collection waits to be served
        while self.waited_until - self.answered_at < self.wait_seconds:
            if self.served():
                self.served_at = self.waited_until
                break
            time.sleep(SAMPLE_SECONDS)
            self.waited_until = time.monotonic()
        self.first_rows = self.store_rows(
            "SELECT COUNT(*) FROM items WHERE collection_id = ?", self.collection_id)[0][0]

    def log_growth(self, start, end, first=None, last=None):
        """The samples between ``start`` and ``end``, and the frames written to the store log meanwhile.

        The log's growth is the frames written (``frames_written``): the rate that the disk budget multiplies by a
        snapshot's lifetime. Every writer of the store writes this one log: the Records saves, the page saves and
        the derived writes that follow them, and the create.
        """
        with self.lock:
            samples = [sample for sample in self.wal if start <= sample[0] <= end]
        logs = [first, *(log for *_, log in samples), last]
        frames = frames_written(logs)
        written = None if frames is None else frames * next(log[1] for log in logs if log is not None)
        seconds = end - start
        return samples, {
            "wal_frames_written": frames, "wal_written_bytes": written,
            "wal_written_bytes_per_second": written / seconds if written is not None and seconds > 0 else None,
        }

    def copy_summary(self, fill, saves, page_saves):
        """One snapshot copy: its lifetime, the log's growth meanwhile and the saves that committed inside it.

        The log file's bytes show the disk that the log took meanwhile.
        """
        start, end = fill["started_at"], fill.get("finished_at")
        if end is None:
            return {"status": "still_running"}
        samples, growth = self.log_growth(start, end, fill["log_at_start"], fill["log_at_end"])
        # A log file that does not exist takes no disk.
        sizes = [size or 0 for size in (fill["wal_bytes_at_start"], *(sample[1] for sample in samples),
                                        fill["wal_bytes_at_end"])]
        with self.cell.lock:
            reads = [read["ms"] for read in self.cell.reads
                     if start <= read["started_at"] and read["started_at"] + read["ms"] / 1000 <= end]
        return {
            "snapshot_seconds": end - start, "stopped_by": fill.get("stopped_by"), **growth,
            "wal_file_bytes_at_start": sizes[0], "wal_file_bytes_peak": max(sizes),
            "wal_file_growth_bytes": max(sizes) - sizes[0],
            # Sampled every SAMPLE_SECONDS, so a copy shorter than that may show none.
            "wal_frames_held_peak": max((sample[2] for sample in samples), default=None),
            "saves_started_and_committed_inside": sum(
                save["outcome"] == "committed" and start <= save["started_at"] and save["finished_at"] <= end
                for save in saves),
            "page_saves_started_and_committed_inside": sum(
                save["committed"] is True and start <= save["started_at"] and save["finished_at"] <= end
                for save in page_saves),
            "reads_started_and_finished_inside": len(reads),
            "read_ms_inside": {"p50": percentile(reads, 0.5), "p95": percentile(reads, 0.95)},
        }

    def disk_summary(self, start, end):
        """The peak stage space and each volume's least free space between ``start`` and ``end``, and that space
        above the reserve. The code names one disk reserve, the import's, which the operator sets."""
        with self.lock:
            samples = [sample for sample in self.disk if start <= sample[0] <= end]
        reserve = cloud_import.reserve_bytes_from_env()
        volumes = []
        for device, (_, holds) in self.volumes.items():
            free = min((sample[2][device] for sample in samples), default=None)
            volumes.append({"holds": holds, "free_bytes_min": free,
                            "free_bytes_above_reserve_min": None if free is None else free - reserve})
        return {"samples": len(samples), "stage_bytes_peak": max((sample[1] for sample in samples), default=None),
                "reserve_bytes": reserve, "volumes": volumes}

    def head_report_summary(self, holds):
        """Each head report check of this create: its time, how long after the request's last release of the vault
        boundary it started, and the holds of the boundary that overlapped it, its request's own among them."""
        if CONFIRM_PENDING_CREATE is None:
            return {**NOT_MEASURED, "reason": "this code has no head report check"}
        with self.lock:
            reports = [report for report in self.head_reports if report["this_create"]]
        released = [hold["released_at"] for hold in holds if hold["this_create"]]
        checks = []
        for report in reports:
            during = [hold for hold in holds
                      if hold["started_at"] < report["finished_at"] and hold["released_at"] > report["started_at"]]
            left = max((at for at in released if at <= report["started_at"]), default=None)
            checks.append({
                "ms": (report["finished_at"] - report["started_at"]) * 1000,
                "started_seconds_after_request_left_boundary": None if left is None else report["started_at"] - left,
                "under_its_request_hold": any(hold["this_create"] for hold in during),
                "boundary_holds_during": len(during),
                "boundary_hold_operations_during": dict(Counter(hold["operation"] for hold in during)),
            })
        return {"status": "measured" if checks else "not_called", "checks": checks}

    def publication_summary(self, record, create_seq, saves, page_saves):
        """One publication: its time against the deadline that the code gave it, and the copies it made."""
        seconds = record["finished_at"] - record["started_at"] if "finished_at" in record else None
        ceiling = record["ceiling_seconds"]
        return {
            "function": record["function"], "thread": record["thread"],
            "started_after_request_seconds": record["started_at"] - self.started_at,
            "seconds": seconds, "ceiling_seconds": ceiling,
            "share_of_ceiling": seconds / ceiling if seconds is not None and ceiling > 0 else None,
            "outcome": record.get("outcome"), "stopped": record.get("stopped"),
            "covers_create": (None if record.get("commit_seq") is None or create_seq is None
                              else record["commit_seq"] >= create_seq),
            "snapshot_copies": [self.copy_summary(fill, saves, page_saves) for fill in record["fills"]],
        }

    def summary(self, saves, page_saves):
        if self.started_at is None:
            return {"status": "not_started"}
        start, end = self.first_attempt_at, self.served_at or self.waited_until
        create_seq = None
        if self.collection_id is not None:
            found = self.store_rows("SELECT t.commit_seq FROM collections c JOIN txns t ON t.txn_id = c.created_txn "
                                    "WHERE c.collection_id = ?", self.collection_id)
            create_seq = found[0][0] if found else None
        with self.lock:
            publications = [dict(record) for record in self.publications
                            if record["started_at"] <= end and record.get("finished_at", end) >= start]
            holds = [hold for hold in self.holds if hold["released_at"] >= start and hold["started_at"] <= end]
            ticks = [tick for tick in self.ticks if tick["started_at"] <= end and tick["finished_at"] >= start]
        # A publication that copies nothing (another one runs, or the replica is current) only adds noise.
        copies = [record for record in publications if record["fills"] or record["function"] == "publish_replica"]
        timeout = self.cell.manager._mutation_timeout_seconds
        reply = self.reply or {}
        return {
            "request_id": self.request_ids[-1],
            # The last attempt's own time; the refused attempts before it and their codes follow.
            "request_ms": (self.answered_at - self.started_at) * 1000,
            "attempts_refused_before_commit": dict(self.refusals),
            "seconds_from_first_attempt_to_answer": self.answered_at - start,
            # "confirmed" when the call returned; otherwise the code it raised, such as the uncertain acknowledgement.
            "answer": "confirmed" if self.error is None else outcome(self.error),
            "answer_message": None if self.error is None else str(self.error)[:240],
            "reply_outcome": reply.get("outcome"),
            "created_collection_status": (reply.get("created_collection") or {}).get("status"),
            "collection_committed": self.collection_id is not None,
            "first_rows_stored": self.first_rows,
            "served": self.served_at is not None,
            "served_seconds_after_answer": None if self.served_at is None else self.served_at - self.answered_at,
            "wait_limit_seconds": self.wait_seconds,
            "named_copy_ceiling_seconds": getattr(runtime, "PUBLISH_CEILING_SECONDS", None),
            "copies": [self.publication_summary(record, create_seq, saves, page_saves) for record in copies],
            "publication_attempts_without_copy": len(publications) - len(copies),
            "vaults_copying_at_once_peak": vaults_copying_peak(copies, end),
            "saves_committed_during_create": sum(save["outcome"] == "committed" and start <= save["finished_at"] <= end
                                                 for save in saves),
            "page_saves_committed_during_create": sum(save["committed"] is True and start <= save["finished_at"] <= end
                                                      for save in page_saves),
            "log_during_create": self.log_growth(start, end)[1],
            "disk_during_create": self.disk_summary(start, end),
            # The last attempt's parts; the request's own holds of the vault boundary follow.
            "request_parts": self.request_parts,
            "request_holds": [{key: hold[key] for key in ("ms", "operation", "holder_kind", "thread")}
                              for hold in holds if hold["this_create"]],
            # Each store thread create tick that recorded a create span or held the boundary, such as the cutover.
            "store_thread_create_ticks": len(ticks),
            "store_thread_create_tick_parts": [{
                "started_after_answer_seconds": tick["started_at"] - self.answered_at,
                "seconds": tick["finished_at"] - tick["started_at"], "parts": tick["parts"], "holds": tick["holds"],
            } for tick in ticks[-CREATE_TICKS_REPORTED:]],
            "head_report": self.head_report_summary(holds),
            "mutation_timeout_seconds": timeout,
            "longest_hold_of_this_create_ms": max((hold["ms"] for hold in holds if hold["this_create"]), default=None),
            "longest_hold_ms": max((hold["ms"] for hold in holds), default=None),
            "holds_at_or_over_mutation_timeout": sum(hold["ms"] >= timeout * 1000 for hold in holds),
            "longest_holds": [{
                "ms": hold["ms"], "operation": hold["operation"], "holder_kind": hold["holder_kind"],
                "thread": hold["thread"], "this_create": hold["this_create"],
                "after_answer": hold["released_at"] - hold["ms"] / 1000 >= self.answered_at,
            } for hold in sorted(holds, key=lambda hold: hold["ms"], reverse=True)[:5]],
        }


class Cell:
    """One timed cell: the clients, the saver and the maintenance job, and what each recorded."""

    def __init__(self, service, rows, *, contended, readers, seconds, clients, saves_per_second, create=None,
                 create_wait_seconds=0.0, page_load=None):
        self.root, self.server = service.root, runtime._server(service.root)
        self.manager = service.manager
        self.rows, self.contended, self.readers = rows, contended, readers
        self.seconds, self.clients, self.rate = seconds, clients, saves_per_second
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.reads, self.saves, self.units, self.page_saves = [], [], [], []
        self.page_load = page_load
        self.policy_changed_at = None
        self.wal_frames_held = 0  # the most frames that a snapshot kept the store thread from copying
        self.coordinator_gets = []  # seconds each passive coordinator read held the one slot that they share
        self.refusal_examples = {}  # the first message of each refusal code, so a count can be read as a cause
        self.probe = None if create is None else CreateProbe(self, create, create_wait_seconds)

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
                "client": "restricted" if principal is RESTRICTED else "owner", "kind": kind, "started_at": started,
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
                code = reply.get("outcome") or reply_code(reply) or "reply without outcome"
            except Exception as error:  # noqa: BLE001 - every outcome is a measurement
                code = outcome(error)
            finished = time.monotonic()
            with self.lock:
                self.saves.append({"ms": (finished - started) * 1000, "outcome": code, "started_at": started,
                                   "finished_at": finished, "collection": LINKED})
                self.wal_frames_held = max(self.wal_frames_held, self.server._wal_pending)
            next_at += interval
            self.stop.wait(max(0.0, next_at - time.monotonic()))

    def record_page_save(self, save):
        with self.lock:
            self.page_saves.append(save)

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
        with self.timed_coordinator_reads(), (nullcontext() if self.probe is None else self.probe.patches()):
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
        if self.page_load is not None:
            threads.append(threading.Thread(target=self.page_load.run, args=(self.stop, self.record_page_save)))
        creator = None
        if self.probe is not None:
            creator = threading.Thread(target=self.probe.run, args=(self.stop,))
            threads += [creator, threading.Thread(target=self.probe.sample, args=(self.stop,))]
        self.started_at = time.monotonic()
        for thread in threads:
            thread.start()
        try:
            self.stop.wait(self.seconds / 2)
            if self.contended and self.probe is None:
                # A policy change lands mid-cell: an Access exclusion that names nothing the reads touch.
                # Mark the change first, so no read counted before it can have seen the exclusion.
                self.policy_changed_at = time.monotonic()
                access.access_config_path(self.root).write_text("excluded: ['Unrelated/**']\n", encoding="utf-8")
            self.stop.wait(self.seconds / 2)
            if creator is not None:
                # The load goes on until the store serves the new collection, so its copy and cutover run under it.
                creator.join()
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
            "rows": self.rows, "cell": "create" if self.probe else "contended" if self.contended else "idle",
            "arm": "readers" if self.readers else "no readers", "seconds": self.seconds,
            # A create cell runs until the store serves its collection, so its run outlasts the configured seconds.
            "run_seconds": self.stopped_at - self.started_at,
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
            **({} if self.page_load is None else {
                "page_saves": self.page_load.summary(self.page_saves, self.stopped_at - self.started_at)}),
            **({} if self.probe is None else {"create": self.probe.summary(self.saves, self.page_saves)}),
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


def measure_sizes(service, sizes, options, repeats, report, report_path):
    """Load each size in turn and run its contended and idle cells, writing the report after each size."""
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


@pytest.mark.skipif(not os.environ.get("EVERMATTER_RECORDS_DRILL_REPORT"), reason="Explicit load drill")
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
    try:
        measure_sizes(service, sizes, options, repeats, report, report_path)
    except BaseException:
        # The fixture's own stop takes the mutation timeout, too short for a large replica's flush.
        report["stop"] = timed_stop(service, None, deadline_seconds=STOP_SECONDS)
        report_path.write_text(json.dumps(report, indent=2, default=str))
        raise
    have = sizes[-1]
    assert report["cells"], "the drill measured nothing"
    # Last, so the cells above stay comparable with runs from before the create cells existed.
    report["stop_before_store_mode"] = timed_stop(service, have, deadline_seconds=STOP_SECONDS)
    report_path.write_text(json.dumps(report, indent=2, default=str))
    # The switch moves the pages of a stopped vault, so a replica that the stop could not publish ends the drill.
    assert report["stop_before_store_mode"]["outcome"] == "stopped", report["stop_before_store_mode"]
    contract = load_contract()
    reference = contract.references["served-write-load"]
    target = contract.references[reference["load_target"]]
    wait = setting("CREATE_WAIT_SECONDS", 600.0)  # the drill's own bound on the wait, not the code's copy ceiling
    pages = setting("PAGES", target["pages_min"])
    links = min(pages, setting("HUB_LINKS", target["hub_links_min"]))
    rate, clients = reference["contended_saves_per_second"], reference["contended_clients"]
    # Enough of the script for every create cell's run, in whole rounds of its five kinds of save: a cell runs its
    # seconds, or until its create, which waits up to `wait` to commit and as long again to be served.
    saves = 5 * math.ceil(rate * (options["seconds"] + 2 * wait) * repeats / 5)
    started = time.monotonic()
    live, projections = store_mode_service(service, monkeypatch, pages=pages, links=links, saves=saves)
    report["vault_save_load"] = {"pages": pages, "hub_links": links, "scripted_saves": saves,
                                 "pages_at_load_target": pages >= target["pages_min"] and links >= target["hub_links_min"],
                                 "setup_seconds": time.monotonic() - started}
    page_load = PageSaves(live.root, script("records-create", saves, pages), rate, clients)
    try:
        for number in range(repeats):
            cell = Cell(live, have, contended=True, readers=True, create=f"Drill create {have} {number + 1}",
                        create_wait_seconds=wait, page_load=page_load, **options)
            cell.run()
            report["cells"].append(cell.summary())
            report_path.write_text(json.dumps(report, indent=2, default=str))
            if cell.probe.collection_id is not None and cell.probe.served_at is None and number + 1 < repeats:
                # Another create would wait for this one, so it would measure this one's wait.
                report["cells"].append({"rows": have, "cell": "create", "status": "not_run", "count": repeats - number - 1,
                                        "reason": "an earlier create was still unserved after its wait"})
                break
    finally:
        projections.stop()
        pending = authority.PENDING_CREATE in store_meta(live.root)
        report["stop"] = {**timed_stop(live, have, deadline_seconds=STOP_SECONDS), "create_pending": pending}
        report_path.write_text(json.dumps(report, indent=2, default=str))


@contextmanager
def store_records_writer(root, monkeypatch):
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    assert mode.store_mode_for_reads(root)
    stop_writer()
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle, request_scope(OWNER):
        yield CollectionWriter(root, handle)


def drill_manifest(cid, title):
    return sqlite_text(manifest_text()).replace(CID, cid).replace("title: Work", f"title: {title}")


def create_store_records(writer, title):
    cid = str(uuid5(NAMESPACE_URL, f"evermatter-store-records-drill:{title}"))
    manifest = f"Knowledge Base/Records/{title}/_collection.md"
    writer.create_collection(manifest, drill_manifest(cid, title), why="load drill", scaffold=False)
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


def filtering_recovery(root, cid, title, size, paths):
    """Time the first answered filtering read after a manifest change invalidates every row."""
    from test_sensitivity_lineage import HEALTH, withheld_from_external

    from evermatter.governance import store
    from evermatter.vault_store import projector, sensitivity_lineage

    def change(writer):
        with request_scope(OWNER):
            guards = writer.inspect_collection(cid)["lifecycle_guards"]
            revised = drill_manifest(cid, title).replace(f"title: {title}", f"title: {title}\n{HEALTH}")
            writer.revise_collection(cid, manifest_text=revised, why="classify the collection", **guards)
            nonlocal start
            start = time.monotonic()
            assert len(sensitivity_lineage.collection_debt(writer.connection, cid, size + 1)) == size

    assert size > sensitivity_lineage.OVERLAY_ITEMS
    start = None
    projector.store_thread_runner(root, operation="class_drill_change")(change)
    assert start is not None
    refused = Counter()
    while True:
        try:
            hidden = withheld_from_external(root, paths.values())
        except store.GovernanceStoreBusy as error:
            refused[type(error).__name__] += 1
            time.sleep(0.05)
        else:
            assert hidden == {paths["classified"]}
            return {"rows_owed": size, "refusals": dict(refused),
                    "first_answer_ms": (time.monotonic() - start) * 1000}


def filtering_at_page_limit(root, monkeypatch, paths):
    """Hold a full queue constant while timing the caller's ordinary filtering decision."""
    from test_sensitivity_lineage import commit, note, withheld_from_external

    from evermatter.request_latency_contract import load_contract

    limit = derivation.UNDERIVED_CAP
    pages = {
        f"Knowledge Base/Notes/Walk {n}.md": note(
            f'title: Walk {n}\ntype: note\nsources: ["[[Drill Source classified]]", "[[Walk {(n + 1) % limit}]]"]\n',
        ) for n in range(limit)
    }
    with store_records_writer(root, monkeypatch) as writer:
        with monkeypatch.context() as setup:
            setup.setattr(derivation, "committed", lambda *_arguments: None)
            commit(writer, pages)
        count, = writer.connection.execute(
            "SELECT count(*) FROM store_derivation_queue WHERE operation = ?", (derivation.DERIVE,),
        ).fetchone()
        assert count == limit
        samples = []
        targets = [*paths.values(), next(iter(pages))]
        for _ in range(101):
            start = time.monotonic()
            hidden = withheld_from_external(root, targets)
            samples.append((time.monotonic() - start) * 1000)
            assert hidden == {paths["classified"], targets[-1]}
    ceiling = load_contract().bar("store-load-caller-later-read").threshold_ms
    return {"pending_pages": count, **latency_series(samples[1:], ceiling_ms=ceiling, share=0.99)}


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
        title = "Class Dense Drill"
        cid = create_store_records(writer, title)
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
    samples, timeouts = [], 0
    with store_thread(root, startup_seconds=120, shutdown_seconds=120):
        owner = call_as(root, OWNER, query)
        assert [row["count"] for row in owner["rows"]] == list(range(query["limit"]))
        for _ in range(repeats + 1):
            start = time.monotonic()
            try:
                answer = call_as(root, EXTERNAL, query)
            except OpError as error:
                if size == 5_000 or "QUERY_TIMEOUT" not in str(error):
                    raise
                timeouts += 1
                answer = None
            samples.append((time.monotonic() - start) * 1000)
            if answer is None:
                continue
            assert [(row["count"], row["title"]) for row in answer["rows"]] == [
                (index, f"Drill row {index}") for index in released
            ]
        recovery = filtering_recovery(root, cid, title, size, source_paths)
    pending = filtering_at_page_limit(root, monkeypatch, source_paths)
    # A vault's first governed call creates its receipt store, once in the vault's life, so it is reported apart.
    receipt_store_call, *samples = samples
    # The Records load target is p95 for a filtered query with a limit of 100 or less. A restricted caller's reply
    # snapshot digests every value it may read, so at 100,000 rows the query's own deadline bounds it, not this target.
    if size == 5_000:
        query_latency = latency_series(samples, ceiling_ms=300, share=0.95)
    else:
        query_latency = {"samples_ms": samples, "timeouts": timeouts, "bar": False, "verdict": "unbudgeted"}
    path = Path(os.environ[CLASS_REPORT])
    path.with_name(f"{path.stem}-{size}{path.suffix}").write_text(json.dumps({
        "mode": "store", "layout": "class dense", "rows": total, "current_lineage_rows": current,
        "class_bound_rows": classified, "released_rows": total - classified, "query": query_latency,
        "receipt_store_call_ms": receipt_store_call,
        "filtering_recovery": recovery, "filtering_at_page_limit": pending,
    }, indent=2))
    assert query_latency["verdict"] != "failed", query_latency
    assert pending["verdict"] == "observed-within-bar", pending
