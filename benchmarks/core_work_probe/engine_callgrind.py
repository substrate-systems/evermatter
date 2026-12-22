"""The engine's own count of one page read and one search. argv: work engine calls. Each run is a new engine process."""

import collections
import json
import os
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from core_work import engine_count
from read_conformance import coordinator, engine, environment

work, binary, runs = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), int(sys.argv[3])
environment.isolate(work)
from evermatter import deferred_index, read_engine_client, runtime_state, state_paths  # noqa: E402
from evermatter.governance import principal  # noqa: E402

root = work / "vault"
WHO = principal.owner_principal(surface="mcp")
(work / "runtime").mkdir(exist_ok=True)
runtime_state.worker_directory = lambda: work / "runtime"  # a supervised worker shares its custody mark here
store = state_paths.vault_state_dir(root) / "collections.sqlite"


def frame():
    pinned = engine.pin(store)
    index = deferred_index.store_path(root)
    if index.exists():
        pinned["files"][index.name] = read_engine_client.file_identity(index)
    return {"principal": read_engine_client.principal_frame(root, WHO), "budget_ms": 5000, "guard_reserve_ms": 100,
            "store": pinned, "digests": {"connector_boundary": read_engine_client.boundary_digest(root)},
            "state": {"read": read_engine_client.read_frame_state(root)}}


def ask(command, op, arguments, asks):
    with engine.Engine(command, store) as running:
        return [running._client.request(op, arguments, **frame()) for _ in range(asks)]


def count(op, arguments, asks):
    with tempfile.TemporaryDirectory(prefix="probe-") as folder:
        command, counted = engine_count._under_callgrind(binary, "valgrind", Path(folder))
        answers = ask(command, op, arguments, asks)
        return int(engine_count._TOTAL.search(counted.read_text(errors="replace"))[1]), answers


with coordinator.store_mode(work):
    with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as reader:
        names = [row[0] for row in reader.execute("SELECT path FROM store_pages WHERE path LIKE '%Dockside memo.md'")]
    seen, page = collections.Counter(), ""
    with engine.Engine(binary, store) as running:
        for page in names:
            answer = running._client.request("read", {"page": page}, **frame())
            seen[answer.reason or answer.status] += 1
            if answer.status == "served":
                break
    print("asked for", page, dict(seen), flush=True)
    for op, arguments in (("read", {"page": page}), ("search", {"query": "harbor tide"})):
        normal = ask(binary, op, arguments, 2)[1]
        if normal.status != "served":
            print(json.dumps({"engine under callgrind": op, "vault": work.name, "status": normal.status, "reason": normal.reason}), flush=True)
            continue
        start, counts, same = time.monotonic(), [], 0
        for _ in range(runs):
            one, _ = count(op, arguments, 1)
            more, answers = count(op, arguments, 11)
            counts.append((more - one) // 10)
            same += all((answer.status, answer.reply) == (normal.status, normal.reply) for answer in answers)
        print(json.dumps({"engine under callgrind": op, "vault": work.name, "counts": counts, "spread": round((max(counts) - min(counts)) / min(counts), 5),
                          "same reply": f"{same}/{runs}", "minutes": round((time.monotonic() - start) / 60, 1)}), flush=True)
sys.stdout.flush()
os._exit(0)
