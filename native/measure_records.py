"""Measure served records queries on Linux with a fresh, invented store.

Build with cargo build --release --locked --manifest-path native/read-engine/Cargo.toml.
Run with uv run python native/measure_records.py. Pass --binary once per build to
compare on the same store. Cold includes process startup, the grant and the first
reply, with the OS page cache left intact. Warm follows one untimed workload pass.
Peak RSS is the engine's Linux VmHWM, maximised over the processes in each round.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import statistics
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from evermatter import kbdir, memory_refs, read_engine_client, read_gate, runtime_state
from evermatter.collection_store import connection, views
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import owner_principal, request_scope

PAGES = 20_000
REQUESTS = 200
COLLECTIONS = 4
ROWS = 2_048
BATCH = 256
BINARY = Path(__file__).parent / "read-engine/target/release/evermatter-read"
DATE = "2026-04-03"


def collection_id(index):
    return str(uuid.UUID(int=index + 1, version=4))


def manifest(index):
    storage = "strategy: sqlite" if index % 2 else "strategy: markdown-items"
    return f"""---
type: collection
exomem_id: {collection_id(index)}
title: Register {index}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  {storage}
  source: Items
  format_version: 1
item_schema:
  natural_key: [entry]
  fields:
    entry: {{type: string, required: true}}
    score: {{type: integer}}
    day: {{type: date}}
    note: {{type: string}}
    related: {{type: link}}
    details:
      type: object
      properties:
        batch: {{type: integer}}
        label: {{type: string}}
---
"""


def page_path(number):
    return f"Notes/Slip-{number:05d}.md"


def seed_pages(conn):
    # Populate the reader's page and identity tables in one transaction to keep fixture creation out of the timings.
    memory_refs.create_identity_schema(conn)
    with conn:
        for index in range(PAGES):
            path = page_path(index)
            page_id = str(uuid.UUID(int=10_000 + index, version=4))
            heading = f"# Slip {index}\n\n"
            link = f"See [[{page_path((index + 1) % PAGES)}]].\n\n"
            paragraph = f"Invented observations for slip {index}. The specimen was weighed and filed.\n\n"
            body = (heading + link + paragraph * (160 if index % 10 == 0 else 2)).encode()
            digest = hashlib.sha256(body).hexdigest()
            conn.execute(
                "INSERT INTO store_pages(path,body,sha256,size,revision,mtime_ns) VALUES (?,?,?,?,1,1)",
                (path, body, digest, len(body)),
            )
            conn.execute(
                "INSERT INTO identities(path,exomem_id,raw_id,source_hash,status) VALUES (?,?,?,?,'valid')",
                (path, page_id, page_id, digest),
            )


def seed_collections(root, handle):
    writer = CollectionWriter(root, handle)
    source = kbdir.managed_join("Evidence/slips.md")
    path = root / source
    path.parent.mkdir(parents=True)
    path.write_text("---\ntype: evidence\n---\n\nInvented slips.\n", encoding="utf-8")
    for index in range(COLLECTIONS):
        cid = collection_id(index)
        outcome = writer.create_collection(
            kbdir.managed_join(f"Records/Register-{index}/_collection.md"), manifest(index), why="Measure an invented register",
            scaffold=False,
        )
        guard = outcome["after_container_hash"]
        for start in range(0, ROWS, BATCH):
            rows = [
                {"item": {
                    "entry": f"Sample {number:05d}",
                    "score": (number * 73 + index) % 4099,
                    "day": f"2026-04-{number % 28 + 1:02d}",
                    "note": f"Sample {number} was filed after inspection. " * (24 if number % 8 == 0 else 2),
                    "related": page_path((index * ROWS + number) % PAGES),
                    "details": {"batch": start // BATCH, "label": f"Tray {number % 29}"},
                }}
                for number in range(start, start + BATCH)
            ]
            outcome = writer.bulk_upsert_records(
                cid, rows=rows, why="Fill an invented register", expected_container_hash=guard, source=source,
            )
            if outcome["counts"]["inserted"] != len(rows):
                raise RuntimeError(outcome["counts"], outcome["rows"][:1])
            guard = outcome["after_container_hash"]


def workload():
    rng = random.Random(63417)
    cases = []
    for index in range(REQUESTS):
        collection = index // 5 % COLLECTIONS
        options = {"limit": 1 + rng.randrange(20)}
        match index % 5:
            case 1:
                options.update(sort_by="score", descending=bool(rng.randrange(2)), filters=[
                    {"column": "score", "op": "gte", "value": rng.randrange(4099)},
                    {"column": "score", "op": "lte", "value": 4000},
                ])
            case 2:
                options.update(sort_by="entry", columns=["entry", "score"], filters=[
                    {"column": "note", "op": "contains", "value": f"Sample {rng.randrange(100)}"},
                ])
            case 3:
                options.update(date_column="day", date_from=DATE, date_to=f"2026-04-{rng.randrange(10, 29):02d}",
                               sort_by="day")
            case 4:
                options.update(columns=["entry", "related"], filters=[
                    {"column": "related", "op": "eq", "value": page_path(collection * ROWS + rng.randrange(ROWS))},
                ])
        cases.append({"action": "query", "collection": collection_id(collection), **options})
    rng.shuffle(cases)
    return cases


def request_frames(scratch, root, path, identity):
    # The fixture has neither an external worker nor release rules. Grant exactly its own collections and file.
    state = read_engine_client.records_frame_state(root, {"action": "query"}, flat=True, pending_saves=0)
    state.update(store_mode=True, admitted=[collection_id(index) for index in range(COLLECTIONS)],
                 day={"today": DATE, "offsets": [[-2208988800, 0]]})
    with patch.object(runtime_state, "worker_directory", return_value=scratch):
        read_gate.publish(root, (identity["store_id"], identity["instance_id"], 1))
    return {
        "principal": read_engine_client.principal_frame(root, owner_principal(surface="mcp")),
        "budget_ms": 10_000,
        "guard_reserve_ms": 100,
        "digests": {"governance": read_engine_client.governance_digest(root),
                    "connector_boundary": read_engine_client.boundary_digest(root)},
        "store": {"root": str(path.parent), **identity, "gate": read_gate.frame_paths(root, scratch),
                  "files": {path.name: read_engine_client.file_identity(path)}},
        "state": {"records": state},
    }


@contextmanager
def engine(binary, socket):
    process = subprocess.Popen([binary, "--socket", socket, "--watch-stdin"], stdin=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 10
        # Binding creates the socket path before the listener is ready.
        while process.poll() is None and time.monotonic() < deadline:
            try:
                read_engine_client.probe(socket)
                break
            except read_engine_client.EngineFailure as error:
                if error.reason != "engine_unavailable":
                    raise
                time.sleep(0.0005)
        else:
            raise RuntimeError(f"Engine failed to start: {binary}")
        client = read_engine_client.ReadEngineClient(socket, hard_bound_ms=10_000, connect_timeout=10)
        client.reopen_store(1)
        yield client, process.pid
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        socket.unlink(missing_ok=True)


def peak_rss(pid):
    with Path(f"/proc/{pid}/status").open() as status:
        for line in status:
            if line.startswith("VmHWM:"):
                return int(line.split()[1])
    raise RuntimeError(f"No VmHWM for engine PID {pid}")


def measure(binary, socket, requests, frame, cold):
    def ask(client, args):
        result = client.request("records", args, **frame)
        if result.status != "served" or "rows" not in result.reply:
            raise RuntimeError(args, result.status, result.reason, result.reply)
        return result

    samples = []
    peak = 0
    digest = hashlib.sha256()

    def remember(result):
        data = (result.reply, result.records, result.intents, result.revision)
        digest.update(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())

    if cold:
        for args in requests:
            start = time.perf_counter_ns()
            with engine(binary, socket) as (client, pid):
                result = ask(client, args)
                samples.append(time.perf_counter_ns() - start)
                peak = max(peak, peak_rss(pid))
            remember(result)
    else:
        with engine(binary, socket) as (client, pid):
            for args in requests:
                ask(client, args)
            for args in requests:
                start = time.perf_counter_ns()
                result = ask(client, args)
                samples.append(time.perf_counter_ns() - start)
                remember(result)
            peak = peak_rss(pid)

    return {
        "requests": len(samples),
        "median_ms": round(statistics.median(samples) / 1e6, 3),
        "p95_ms": round(sorted(samples)[math.ceil(len(samples) * 0.95) - 1] / 1e6, 3),
        "peak_rss_kib": peak,
        "reply_sha256": digest.hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, action="append", help="release engine, repeat to compare builds")
    parser.add_argument("--rounds", default=3, type=int)
    parser.add_argument("--warm-only", action="store_true", help="omit process restarts when collecting a profile")
    args = parser.parse_args()
    binaries = [path.resolve(strict=True) for path in args.binary or [BINARY]]
    if args.rounds < 1:
        parser.error("--rounds must be positive")

    requests = workload()
    with tempfile.TemporaryDirectory(prefix="measure-records-") as directory:
        scratch = Path(directory)
        with patch.dict(os.environ, {"EVERMATTER_STATE_ROOT": str(scratch / "state")}):
            root = scratch / "vault"
            root.mkdir()
            path = connection.store_path(root)
            with request_scope(owner_principal(surface="mcp")), connection.open_writer(path, lease_check=lambda: True) as handle:
                seed_pages(handle.connection)
                seed_collections(root, handle)
                identity = views.store_identity(handle.connection)
                frame = request_frames(scratch, root, path, identity)

            modes = (False,) if args.warm_only else (False, True)
            expected = None
            for round_number in range(1, args.rounds + 1):
                order = binaries if round_number % 2 else list(reversed(binaries))
                for binary in order:
                    for cold in modes:
                        result = measure(binary, scratch / "read.sock", requests, frame, cold)
                        expected = expected or result["reply_sha256"]
                        if result["reply_sha256"] != expected:
                            raise RuntimeError(f"Reply mismatch in round {round_number}: {binary}")
                        print(json.dumps({"round": round_number, "binary": str(binary),
                                          "mode": "cold" if cold else "warm", **result}), flush=True)


if __name__ == "__main__":
    main()
