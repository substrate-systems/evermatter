"""Prove the cell comparison on an installed image and a fresh invented vault."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import resource
import tempfile
import time
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from statistics import median, quantiles
from uuid import uuid4

PAIR_COUNT = 1000
#: Fewer different requests than this prove too little about a command, however often they are repeated.
DISTINCT_COUNT = 100
SIZES = {"small": 32, "middle": 360, "large": 1000}
ROWS = 60
BUSY_TRIES = 20
INSIGHTS = "Knowledge Base/Notes/Insights"
LONG_TEXTS = [f"Knowledge Base/Sources/Documents/Water log {number}.md" for number in range(2)]
#: Closes one folder of pages and the ledger to the owner.
WITHHELD = {
    "scopes": 'id: 01ARZ3NDEKTSV4RRFFQ69G5FAW\nname: Closed\npaths: ["Notes/Insights/**", "Records/**"]\n',
    "rules": 'id: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAW"]\naudience: owner\nceiling: 0\n',
}


def page_forms(pages: int, ask) -> list[tuple[str, dict]]:
    """Each way to read a page, with its name. ``ask`` gives Python's reply, which names the units and the next window."""
    forms = []
    for number in range(min(pages, 32)):
        path = f"{INSIGHTS}/Water reading {number}.md"
        whole = ask({"path": path})
        forms += [
            ("page", {"path": path}), ("ref", {"path": whole["ref"]}), ("title", {"path": f"Water reading {number}"}),
            ("no extension", {"path": path.removesuffix(".md")}), ("frontmatter", {"path": path, "frontmatter_only": True}),
            ("raw", {"path": path, "include_raw": True}), ("units", {"path": path, "units": True}),
        ]
        forms += [("unit", {"path": path, "unit_ref": unit["unit_ref"]})
                  for unit in ask({"path": path, "units": True})["units"] if unit.get("unit_ref")]
    for path in LONG_TEXTS:
        forms.append(("first window", {"path": path}))
        offset = ask({"path": path})["window"]["next_offset"]
        while offset is not None:
            forms.append(("next window", {"path": path, "offset": offset}))
            offset = ask({"path": path, "offset": offset})["window"]["next_offset"]
    return forms


def record_forms(collection: str, ask) -> list[tuple[str, dict]]:
    """Queries that differ in what they filter, how they sort, which fields they show and which page they ask for."""
    base = {"action": "query", "collection": collection}
    filters = [[]] + [[{"column": column, "op": op, "value": value}] for column, op, value in (
        ("slug", "eq", "entry-7"), ("slug", "startswith", "entry-1"), ("slug", "in", ["entry-2", "entry-30", "none"]),
        ("word_count", "gte", 40), ("exact_text", "contains", "sample 3"), ("published_at", "exists", None),
        ("slug", "eq", "none"),
    )]
    filters.append([{"column": "word_count", "op": "lt", "value": 45}, {"column": "slug", "op": "ne", "value": "entry-7"}])
    orders = {}, {"sort_by": "slug"}, {"sort_by": "word_count", "descending": True}, {"sort_by": "published_on"}
    shown = {
        "one row": {"limit": 1}, "seven rows": {"limit": 7}, "default page": {},
        "fields": {"columns": ["slug", "word_count"], "limit": 25}, "full rows": {"detail": "full", "limit": 5},
    }
    forms = []
    for where in filters:
        kept = {"filters": where} if where else {}
        forms += [(f"{'filter' if where else 'all'}, {'sorted' if order else 'unsorted'}, {name}",
                   {**base, **kept, **order, **fields}) for order in orders for name, fields in shown.items()]
        forms += [(aggregate.partition(":")[0], {**base, **kept, "aggregate": aggregate})
                  for aggregate in ("count", "sum:word_count", "max:word_count", "group:word_count", "distinct:slug")]
    forms += [("dates", {**base, "date_column": "published_on", "limit": 10, **dates})
              for dates in ({"date_from": "2026-09-05"}, {"date_to": "2026-09-05"},
                            {"date_from": "2026-09-03", "date_to": "2026-09-20", "sort_by": "slug"})]
    for order in orders:
        walk = {**base, **order, "limit": 7}
        more = ask(walk)["continuation"]
        while more is not None:
            forms.append(("next page", {**walk, "continuation": more}))
            more = ask({**walk, "continuation": more})["continuation"]
    return forms


def withhold(root: Path) -> None:
    for kind, text in WITHHELD.items():
        directory = root / "Knowledge Base" / "_Governance" / kind
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "closed.yaml").write_text(f"governance_version: 1\n{text}", encoding="utf-8")


def seed(root: Path, home: Path, fixture, size: int) -> None:
    from evermatter import cell_init, cell_store, writer_lease
    from evermatter.collection_store import capability
    from evermatter.governance.principal import library_scope
    from evermatter.record_memory import record_memory

    with library_scope():
        cell_init.run_cell_init(root, host_root=home)
        directory = root / INSIGHTS
        directory.mkdir(parents=True, exist_ok=True)
        for number in range(size):
            title = f"Water reading {number}"
            (directory / f"{title}.md").write_text(
                f"---\ntitle: {title}\ntype: insight\nstatus: active\nevermatter_id: {uuid4()}\n"
                f"---\n# {title}\n\nTaken after [[Water reading {(number + 1) % size}]].\n\n## Observations\n\n"
                f"- [fact] The sample held {number} litres. #sample\n- [finding] Reading {number} was clear.\n",
                encoding="utf-8",
            )
        for path in LONG_TEXTS:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            text = "\n\n".join(f"Entry {line} of the log says that the water was clear." for line in range(1500))
            (root / path).write_text(f"---\ntype: source\nevermatter_id: {uuid4()}\n---\n\n# {Path(path).stem}\n\n"
                                     f"## Extracted text\n\n{text}\n", encoding="utf-8")
        path = fixture.LEDGER_COLLECTION_PATH
        record_memory(root, "create", manifest_path=path, scaffold=True,
                      manifest_text=fixture.LEDGER_MANIFEST_TEXT, why="Seed a rehearsal ledger")
        for number in range(ROWS):
            day = f"2026-09-{number % 28 + 1:02}"
            record_memory(root, "append", collection=path, why="Add a rehearsal record", item=fixture.ledger_item(
                published_on=day, slug=f"entry-{number}", published_at=f"{day}T09:30:00+00:00",
                word_count=number * 7 % 50, exact_text=f"Water sample {number}.\n\nIt was clear."))
        capability.RELEASED |= {capability.VAULT_STORE_CLOUD_V1}
        migrated = cell_store.run_in_cell(root, host_root=home, key="migrate:0123abcd")
        if migrated["last_outcome"] != cell_store.MIGRATED:
            raise RuntimeError("the invented vault did not migrate")
        writer_lease.stop_server_lifecycle()


async def run(name: str, fixture, pairs: int) -> None:
    from evermatter import cell_read_comparison as compare
    from evermatter import (
        cell_read_engine,
        cell_traffic,
        commands,
        read_door,
        read_door_serve,
        writer_lease,
    )
    from evermatter.cell_read_night import RESTART_READS, Night
    from evermatter.cli_ops import OpError
    from evermatter.command_surface import _released_projection, mcp_call_arguments
    from evermatter.governance.principal import cloud_owner_principal
    from evermatter.read_engine_supervisor import resident_bytes

    pages = SIZES[name]
    with tempfile.TemporaryDirectory(prefix="cell-comparison-", ignore_cleanup_errors=True) as directory:
        base = Path(directory)
        vault, home = base / "vault", base / "host"
        home.mkdir()
        cell_id = "abcdefghijklmnop"
        os.environ.update({
            "EVERMATTER_VAULT_PATH": str(vault),
            "EVERMATTER_CONFIG_PATH": str(home / "config.json"),
            "EVERMATTER_WRITER_LEASE_STATE_DIR": str(home / "lease"),
            "EVERMATTER_STATE_ROOT": str(home / "state"), "EVERMATTER_CLOUD_CELL": "1",
            "EVERMATTER_CLOUD_CELL_ID": cell_id, "EVERMATTER_CLOUD_CELL_TOKEN": "f" * 64,
            "EVERMATTER_CLOUD_RESOURCE_POLICY": "service-v1", "EVERMATTER_CLOUD_READ_ENGINE": "on",
            "EVERMATTER_READ_DOOR_READ_MEMORY": "shadow", "EVERMATTER_READ_DOOR_RECORD_MEMORY": "shadow",
            "EVERMATTER_DISABLE_EMBEDDINGS": "1", "EVERMATTER_DISABLE_CLIP": "1",
            "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1", "EVERMATTER_LOG_DIR": str(base / "logs"),
        })
        await asyncio.to_thread(seed, vault, home, fixture, pages)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

        @asynccontextmanager
        async def service(_):
            await asyncio.to_thread(writer_lease.start_server_lifecycle)
            try:
                yield None
            finally:
                await asyncio.to_thread(writer_lease.stop_server_lifecycle)

        traffic = cell_traffic.CellTraffic(home / "traffic.json")
        async with cell_read_engine.lifespan(service, vault)(None):
            worker = compare.Worker(vault, traffic, "rehearsal-image", lambda: cell_read_engine._running,
                                    read_door_serve.serve_cell, cell_id)
            deadline = time.monotonic() + 30
            while not worker.ready() and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            if not worker.ready() or not worker.admits():
                raise RuntimeError("the child or its memory protection was unavailable")
            who = cloud_owner_principal(cell_id, surface="mcp")
            by_name = {command.name: command for command in commands.PRODUCT_COMMANDS}
            totals = Counter()
            reads = {command: [] for command in compare.COMMANDS}
            equal = {command: {} for command in compare.COMMANDS}
            unequal = Counter()
            passes = []
            peak = 0
            finished = worker.driver.engine_finished

            def engine_finished(command: str, reason: str | None) -> None:
                passes.append(reason)
                finished(command, reason)

            worker.driver.engine_finished = engine_finished

            def request_of(command_name: str, asked: dict):
                command = by_name[command_name]
                args = mcp_call_arguments(command, 1, asked)

                def render(reply, _):
                    return _released_projection(command, vault, args, reply, omit_rendered=True)

                return compare.ReadRequest(command, args, who, None, render, worker.owner)

            busy = 0

            def python_copy(request):
                """Python's copy. A store that is busy with its lease says to send the same read again, so do that."""
                nonlocal busy
                for _ in range(BUSY_TRIES):
                    try:
                        return worker.python(request)
                    except OpError as error:
                        if error.code != "COLLECTION_STORE_BUSY":
                            raise
                        busy += 1
                        time.sleep(0.2)
                return worker.python(request)

            def ask(command_name: str, asked: dict) -> dict:
                body = python_copy(request_of(command_name, asked)).body
                if body is None:
                    raise RuntimeError("Python did not answer a request that the rehearsal is built from")
                return json.loads(body)["data"]

            def refused(command_name: str, asked: dict) -> list[str] | None:
                """Why Python and why the engine show nothing for this request, or None when one of them does."""
                request = request_of(command_name, asked)
                try:
                    python = python_copy(request)
                    why = python.refusal
                except OpError as error:
                    python, why = None, error.code
                if (python is not None and python.body is not None or not worker.ready()
                        or worker.engine_copy(request).body is not None):
                    return None
                return [str(why), str(passes[-1])]

            forms = {
                compare.PAGE: await asyncio.to_thread(page_forms, pages, lambda asked: ask(compare.PAGE, asked)),
                compare.RECORDS: await asyncio.to_thread(
                    record_forms, fixture.LEDGER_COLLECTION_PATH, lambda asked: ask(compare.RECORDS, asked)),
            }
            for found in forms.values():
                random.Random(0).shuffle(found)  # so that a short run asks for every kind too

            def paired(command_name: str, number: int) -> None:
                nonlocal peak
                form, asked = forms[command_name][number % len(forms[command_name])]
                request = request_of(command_name, asked)
                start = time.monotonic()
                python = python_copy(request)
                middle = time.monotonic()
                engine = worker.engine_copy(request)
                reads[command_name].append(((middle - start) * 1000, (time.monotonic() - middle) * 1000))
                verdict = compare.decide(python, engine, moved=False, delivered=False)
                totals[command_name, verdict.verdict] += 1
                if verdict.equal:
                    equal[command_name][worker.driver.distinct(request.arguments)] = form
                else:
                    unequal[command_name, form, verdict.verdict, ",".join(verdict.classes), passes[-1] or "served"] += 1
                child = worker.engine()
                child_bytes = resident_bytes(child.pid) if child.pid is not None else None
                worker_bytes = resident_bytes(os.getpid())
                if child_bytes is None or worker_bytes is None:
                    raise RuntimeError("a rehearsal memory sample was unavailable")
                sample = worker_bytes + child_bytes
                peak = max(sample, peak)

            for number in range(pairs):
                for command in compare.COMMANDS:
                    await asyncio.to_thread(paired, command, number)
            old_child = worker.engine().pid
            restarted = await worker.restart() and worker.engine().pid != old_child
            restart_counts = Counter()
            if restarted:
                before_restart_counts = totals.copy()
                for number in range(RESTART_READS):
                    for command in compare.COMMANDS:
                        await asyncio.to_thread(paired, command, number)
                restart_counts = totals - before_restart_counts
                totals = before_restart_counts
            # One wake-up after 30 seconds uses the same pacing path as the real night.
            worker.started -= compare.IDLE_SECONDS
            night = Night(worker, now=lambda: datetime(2000, 1, 1, tzinfo=UTC))
            await night.tick()
            first = night.next
            traffic.request_started()
            try:
                await night.tick()
                paced = first > time.monotonic() and night.next == first
            finally:
                traffic.request_finished()
            # A page and a ledger that do not exist, and then a page and the ledger that were both read above.
            missing = {
                compare.PAGE: await asyncio.to_thread(refused, compare.PAGE, {"path": f"{INSIGHTS}/No such reading.md"}),
                compare.RECORDS: await asyncio.to_thread(
                    refused, compare.RECORDS, {"action": "query", "collection": "Knowledge Base/Records/None/_collection.md"}),
            }
            await asyncio.to_thread(withhold, vault)
            withheld = {
                compare.PAGE: await asyncio.to_thread(refused, compare.PAGE, {"path": f"{INSIGHTS}/Water reading 0.md"}),
                compare.RECORDS: await asyncio.to_thread(
                    refused, compare.RECORDS, {"action": "query", "collection": fixture.LEDGER_COLLECTION_PATH}),
            }
            distinct = {command: len(found) for command, found in equal.items()}
            print(json.dumps({
                "vault_shape": name,
                "different_requests_equal": distinct,
                "equal_forms": {command: dict(sorted(Counter(found.values()).items())) for command, found in equal.items()},
                "not_equal": [[*what, count] for what, count in sorted(unequal.items())],
                "missing_refused_by": missing,
                "withheld_refused_by": withheld,
                "counts": [{"command": command, "verdict": verdict, "count": count}
                           for (command, verdict), count in sorted(totals.items())],
                "python_asked_again_while_busy": busy,
                "child_restarted": restarted,
                "after_restart_equal": {command: restart_counts[command, compare.Verdict.SAME]
                                         for command in compare.COMMANDS},
                "paced_and_yielded": paced,
                "summed_process_rss_peak_bytes": peak,
                "copy_median_ms": {command: [median(column) for column in zip(*values, strict=True)]
                                   for command, values in reads.items()},
                "copy_p95_ms": {command: [quantiles(column, n=20, method="inclusive")[-1]
                                          for column in zip(*values, strict=True)]
                                for command, values in reads.items()},
                "route_budget_ms": {command: read_door.budget_ms(command) for command in compare.COMMANDS},
            }, sort_keys=True))
            if not restarted or not paced or any(
                totals[command, compare.Verdict.SAME] != pairs
                or distinct[command] < DISTINCT_COUNT
                or not missing[command] or not withheld[command]
                or restart_counts[command, compare.Verdict.SAME] != RESTART_READS
                for command in compare.COMMANDS
            ):
                raise SystemExit(1)


def main() -> None:
    import record_fixtures

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shape", choices=SIZES)
    parser.add_argument("--pairs", type=int, default=PAIR_COUNT, help="how many pairs to compare for each command")
    given = parser.parse_args()
    asyncio.run(run(given.shape, record_fixtures, given.pairs))


if __name__ == "__main__":
    main()
